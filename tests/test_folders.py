from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from merodita.folders import FolderStore, is_audio_path, path_key
from merodita.models import Track
from merodita.paths import AppPaths


def _song(root: Path, name: str) -> Path:
    path = root / name
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(b"test fixture")
    return path


def _tracks(*paths: Path) -> list[Track]:
    return [Track(i, str(p), p.stem) for i, p in enumerate(paths, 1)]


def test_unicode_scan_scopes_and_persistence(tmp_path):
    paths = AppPaths(tmp_path / "data")
    root = tmp_path / "音乐 Music"
    a = _song(root, "艺人/专辑/A.FLaC")
    b = _song(root, "b.MP3")
    c = _song(tmp_path / "音乐 Music-副本", "专辑.mp3")
    _song(root, "艺人/说明.txt")
    tracks = _tracks(b, c, a, Path(str(b).swapcase()))
    store = FolderStore(paths)
    assert store.add(root) == store.add(str(root).upper()) == str(root)
    assert store.roots() == [str(root)]
    assert is_audio_path(a) and not is_audio_path("歌曲.mp3.tmp")
    assert set(store.scan(root)) == {str(a), str(b)}
    assert store.tracks(root, tracks) == [tracks[0], tracks[2]]
    assert store.tracks(root, tracks, "艺人") == [tracks[2]]
    assert store.tracks(root, tracks, a.parent) == [tracks[2]]
    assert store.tracks(root, tracks, "../音乐 Music-副本") == []
    store.add(a.parent)
    store.exclude(root, [a, a, str(a).swapcase(), c])
    store = FolderStore(paths)
    assert store.roots() == [str(root), str(a.parent)]
    assert store.excluded(root) == [str(a)]
    assert store.scan(root) == [str(b)]
    assert store.tracks(root, tracks) == [tracks[0]]
    assert store.tracks(a.parent, tracks) == [tracks[2]]
    store.remove(root)
    store.record_scan(root, [a])  # 过期的后台结果不会恢复旧目录
    assert FolderStore(paths).roots() == [str(a.parent)]
    assert a.read_bytes() == b.read_bytes() == b"test fixture"
    assert not paths.db_path.exists()


def test_scan_snapshots_hide_missing_and_restore(tmp_path):
    paths = AppPaths(tmp_path / "data")
    store = FolderStore(paths)
    root = tmp_path / "音乐"
    a = _song(root, "专辑/a.mp3")
    b = _song(root, "b.flac")
    c = root / "无文件.mp3"
    tracks = _tracks(a, b, c)
    store.add(root)
    store.add(a.parent)
    store.record_scan(a.parent, [])
    assert store.tracks(a.parent, tracks) == []
    assert store.tracks(root, tracks) == tracks
    store.record_scan(root, store.scan(root))
    assert FolderStore(paths).tracks(root, tracks) == tracks[:2]
    store.exclude(root, [a])
    store.record_scan(root, store.scan(root))
    store.record_added([a, c])
    assert store.tracks(a.parent, tracks) == tracks[:1]
    assert store.tracks(root, tracks) == tracks[1:]
    store.record_scan(root, store.scan(root))
    store.include(root, [str(a.relative_to(root)).upper()])
    assert FolderStore(paths).tracks(root, tracks) == tracks[:2]
    assert path_key(a) == path_key(str(a).swapcase())
    b.unlink()
    store.record_scan(root, store.scan(root))
    assert FolderStore(paths).tracks(root, tracks) == tracks[:1]
    store.record_scan(root, [])
    assert FolderStore(paths).tracks(root, tracks) == []


def test_cancel_and_offline_keep_snapshot(tmp_path):
    paths = AppPaths(tmp_path / "data")
    store = FolderStore(paths)
    root = tmp_path / "音乐"
    a = _song(root, "A/a.mp3")
    store.add(root)
    store.record_scan(root, store.scan(root))
    before = store.path.read_bytes()
    cancelled = iter([False, False, True])
    with pytest.raises(InterruptedError):
        store.scan(root, cancel=lambda: next(cancelled))
    root.rename(tmp_path / "offline")
    with pytest.raises(OSError):
        store.scan(root)
    assert store.path.read_bytes() == before
    assert FolderStore(paths).tracks(root, _tracks(a)) == _tracks(a)


def test_atomic_replace_failure_keeps_disk_and_ui(tmp_path, monkeypatch):
    paths = AppPaths(tmp_path / "data")
    store = FolderStore(paths)
    root = tmp_path / "音乐"
    store.add(root)
    before = store.path.read_bytes()

    def denied(*args):
        raise PermissionError("write denied")

    monkeypatch.setattr("merodita.folders.os.replace", denied)
    with pytest.raises(PermissionError):
        store.exclude(root, [root / "song.mp3"])
    assert store.excluded(root) == []
    assert store.path.read_bytes() == before
    assert not list(paths.root.glob("*.tmp"))


def test_background_add_and_hide_are_serialized(tmp_path):
    paths = AppPaths(tmp_path / "data")
    store = FolderStore(paths)
    folder = tmp_path / "音乐"
    store.add(folder)
    store.record_scan(folder, [])
    files = [folder / f"{i}.mp3" for i in range(10)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(store.record_added, [p]) for p in files]
        jobs.append(pool.submit(store.exclude, folder, files[:3]))
        for job in jobs:
            job.result()
    tracks = _tracks(*files)
    assert FolderStore(paths).tracks(folder, tracks) == tracks[3:]


@pytest.mark.parametrize("content", [b"{", b'[]', b'{"version":2,"roots":[]}', b'\xff'])
def test_corrupt_config_is_not_overwritten(tmp_path, content):
    paths = AppPaths(tmp_path)
    config = tmp_path / "folders.json"
    config.write_bytes(content)
    store = FolderStore(paths)
    assert store.load_error and store.roots() == []
    with pytest.raises(OSError):
        store.add(tmp_path / "音乐")
    assert config.read_bytes() == content
