from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.paths import AppPaths
from merodita.relocation import relocate_missing_tracks
from merodita.ui import main_window as ui


def _wav(path: Path, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.zeros((int(44100 * seconds), 2), dtype=np.float32), 44100)


def _add(repo: Repository, path: Path, title: str, seconds: float) -> int:
    track = repo.add_track(
        str(path), title, "Artist", "", int(seconds * 1000), 44100, 2, "wav"
    )
    return track.id


def test_relocation_follows_renamed_folder_and_preserves_track_identity(
    tmp_path: Path,
) -> None:
    library = tmp_path / "library"
    old = library / "樱花霓虹"
    new = library / "新世界音乐"
    _wav(old / "one.wav", 1.0)
    _wav(old / "two.wav", 2.0)
    repo = Repository(tmp_path / "library.db")
    try:
        first = _add(repo, old / "one.wav", "One", 1.0)
        second = _add(repo, old / "two.wav", "Two", 2.0)
        repo.set_track_favorite(first, True)
        repo.increment_play_count(first)
        repo.increment_play_count(first)
        shutil.move(str(old), str(new))

        result = relocate_missing_tracks(repo)
        assert result.changed == 2
        assert not result.not_found
        assert result.scanned_roots == [str(library)]
        by_id = {item.track_id: item for item in result.relocated}
        assert Path(by_id[first].new_path) == new / "one.wav"
        assert Path(by_id[second].new_path) == new / "two.wav"
        one = repo.get_track(first)
        assert one is not None and Path(one.path).is_file()
        assert one.favorite is True and one.play_count == 2
        assert one.title == "One"
        # Re-running on healthy paths is a no-op.
        assert relocate_missing_tracks(repo).changed == 0
    finally:
        repo.close()


def test_relocation_never_assigns_an_already_used_duplicate_path(
    tmp_path: Path,
) -> None:
    library = tmp_path / "library"
    old = library / "old"
    existing = library / "existing"
    other = library / "other"
    _wav(old / "same.wav", 1.0)
    _wav(existing / "same.wav", 1.0)
    repo = Repository(tmp_path / "library.db")
    try:
        missing = _add(repo, old / "same.wav", "Moved copy", 1.0)
        used = _add(repo, existing / "same.wav", "Already used", 1.0)
        other.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old / "same.wav"), str(other / "same.wav"))
        shutil.rmtree(old)

        result = relocate_missing_tracks(repo)
        assert result.changed == 1 and result.relocated[0].track_id == missing
        assert Path(repo.get_track(missing).path) == other / "same.wav"
        assert Path(repo.get_track(used).path) == existing / "same.wav"
    finally:
        repo.close()


def test_relocation_does_not_accept_a_different_duration_file(tmp_path: Path) -> None:
    library = tmp_path / "library"
    old = library / "old"
    other = library / "other"
    _wav(old / "song.wav", 1.0)
    repo = Repository(tmp_path / "library.db")
    try:
        track_id = _add(repo, old / "song.wav", "Song", 1.0)
        other.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old / "song.wav"), str(other / "song.wav"))
        shutil.rmtree(old)
        # Make the only same-name candidate a different recording.
        _wav(other / "song.wav", 3.0)
        old_path = repo.get_track(track_id).path
        result = relocate_missing_tracks(repo)
        assert result.changed == 0
        assert result.not_found == [track_id]
        assert repo.get_track(track_id).path == old_path
    finally:
        repo.close()


def test_stale_duplicate_is_merged_without_losing_playlists_stats_or_newest_scene(
    tmp_path: Path,
) -> None:
    library = tmp_path / "library"
    old = library / "old" / "dup.wav"
    new = library / "new" / "dup.wav"
    _wav(old, 1.0)
    _wav(new, 1.0)
    repo = Repository(tmp_path / "library.db")
    try:
        stale = _add(repo, old, "Duplicate copy", 1.0)
        kept = _add(repo, new, "Kept copy", 1.0)
        repo.set_track_favorite(stale, True)
        repo.increment_play_count(stale)
        repo.increment_play_count(stale)
        repo.increment_play_count(kept)
        first_playlist = repo.get_or_create_playlist("樱花霓虹")
        second_playlist = repo.get_or_create_playlist("新世界音乐")
        repo.add_tracks_to_playlist(first_playlist.id, [stale])
        repo.add_tracks_to_playlist(second_playlist.id, [kept])
        headphone = repo.add_headphone("Target", tmp_path / "curve.csv", 2, 20.0, 20000.0)
        repo.ensure_scene(kept, 1000, target_id=None)
        repo.ensure_scene(stale, 1000, target_id=headphone.id)
        repo.connection.execute(
            "UPDATE scenes SET updated_at = ? WHERE track_id = ?",
            ("2026-12-26T10:00:00+08:00", kept),
        )
        repo.connection.execute(
            "UPDATE scenes SET updated_at = ? WHERE track_id = ?",
            ("2026-12-27T10:00:00+08:00", stale),
        )
        repo.connection.commit()
        shutil.rmtree(library / "old")

        result = relocate_missing_tracks(repo)
        assert result.changed == 1 and len(result.merged) == 1
        assert result.merged[0].duplicate_id == stale and result.merged[0].kept_id == kept
        assert repo.get_track(stale) is None
        track = repo.get_track(kept)
        assert track is not None and track.favorite is True and track.play_count == 3
        assert [item.id for item in repo.list_playlist_tracks(first_playlist.id)] == [kept]
        assert [item.id for item in repo.list_playlist_tracks(second_playlist.id)] == [kept]
        scene = repo.get_scene(kept)
        assert scene is not None
        assert scene.segments[0].target_id == headphone.id
        assert not [t for t in repo.list_tracks() if not Path(t.path).is_file()]
        assert relocate_missing_tracks(repo).changed == 0
    finally:
        repo.close()


def test_main_window_automatically_recovers_moved_library_on_startup(
    tmp_path: Path,
) -> None:
    app = QApplication.instance() or QApplication([])
    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    library = tmp_path / "music"
    old = library / "old folder"
    new = library / "renamed folder"
    _wav(old / "moved.wav", 1.0)
    track_id = _add(repo, old / "moved.wav", "Moved", 1.0)
    shutil.move(str(old), str(new))
    win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    try:
        assert win._relocation_result.changed == 1
        track = win._track_by_id(track_id)
        assert track is not None and Path(track.path).is_file()
        assert Path(track.path) == new / "moved.wav"
        assert win._current_track is not None and win._current_track.id == track_id
    finally:
        win._shutdown_resources()
        win.close()
        repo.close()
        app.processEvents()
