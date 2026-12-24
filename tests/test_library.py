from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf
from mutagen.flac import FLAC, Picture
from PIL import Image

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.paths import AppPaths

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def _asset(name: str) -> Path:
    return FIXTURES / name


def _make_test_image(path: Path, mode: str, color: tuple[int, ...]) -> Path:
    Image.new(mode, (96, 96), color).save(path)
    return path


def _write_tagged_flac(path: Path, cover: Path) -> None:
    sample_rate = 44100
    seconds = 1.2
    time_axis = np.arange(int(sample_rate * seconds)) / sample_rate
    left = 0.1 * np.sin(2 * np.pi * 440 * time_axis)
    data = np.stack([left, left], axis=1).astype(np.float32)
    sf.write(str(path), data, sample_rate, format="FLAC")
    audio = FLAC(str(path))
    audio["title"] = "Test Track"
    audio["artist"] = "Test Artist"
    audio["album"] = "Test Album"
    picture = Picture()
    picture.type = 3
    picture.mime = "image/jpeg"
    picture.width = 1080
    picture.height = 1080
    picture.depth = 24
    picture.data = cover.read_bytes()
    audio.add_picture(picture)
    audio.save()


def test_import_curves_photos_tracks_and_persist(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path)
    paths.ensure()
    repo = Repository(paths.db_path)
    library = LibraryService(repo, paths)

    source = library.import_curve(_asset("Sennheiser HD 480 Pro L.csv"), measurement_source="Test")
    target = library.import_curve(_asset("Sennheiser HD 660S2.csv"))
    assert source.measurement_source == "Test"
    assert source.point_count > 1000
    assert target.point_count > 600

    image_dir = tmp_path / "images"
    image_dir.mkdir()
    transparent_photo = library.import_photo(
        _make_test_image(image_dir / "transparent.webp", "RGBA", (28, 96, 160, 150))
    )
    opaque_photo = library.import_photo(
        _make_test_image(image_dir / "opaque.png", "RGB", (30, 70, 110))
    )
    assert transparent_photo.has_alpha
    assert not opaque_photo.has_alpha
    repo.assign_photo(source.id, transparent_photo.id)
    assert repo.get_headphone(source.id).photo is not None

    cover_source = _make_test_image(image_dir / "cover.jpg", "RGB", (40, 100, 150))
    audio_path = tmp_path / "test.flac"
    _write_tagged_flac(audio_path, cover_source)
    track = library.import_track(audio_path)
    assert track.title == "Test Track"
    assert track.artist == "Test Artist"
    assert track.album == "Test Album"
    assert track.cover is not None
    assert track.duration_ms == 1200

    duplicate = library.import_track(audio_path)
    assert duplicate.id == track.id
    assert len(repo.list_tracks()) == 1

    second_cover = library.import_cover(cover_source, name="Custom Cover")
    library.set_track_cover(track.id, second_cover.id)
    assert repo.get_track(track.id).cover.id == second_cover.id
    assert not repo.get_track(track.id).favorite
    repo.set_track_favorite(track.id, True)
    assert repo.get_track(track.id).favorite

    scene = repo.ensure_scene(track.id, track.duration_ms, source_id=source.id, target_id=target.id)
    assert scene.segments[0].target_id == target.id
    repo.close()

    reopened = Repository(paths.db_path)
    assert len(reopened.list_headphones()) == 2
    assert len(reopened.list_tracks()) == 1
    assert reopened.get_track(track.id).cover is not None
    assert reopened.get_track(track.id).favorite
    assert reopened.get_scene(track.id).source_id == source.id
    reopened.close()


def test_folder_import_and_playlists(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    repo = Repository(paths.db_path)
    library = LibraryService(repo, paths)

    folder = tmp_path / "My Album"
    folder.mkdir()
    cover = _make_test_image(tmp_path / "cover.jpg", "RGB", (40, 100, 150))
    _write_tagged_flac(folder / "one.flac", cover)
    _write_tagged_flac(folder / "two.flac", cover)

    playlist, imported, errors = library.import_folder(folder)
    assert playlist.name == "My Album"
    assert not errors
    assert len(imported) == 2
    assert repo.playlist_track_ids(playlist.id) == [track.id for track in imported]
    assert len(repo.list_playlist_tracks(playlist.id)) == 2

    # 再扫描一次不应重复入库或重复加入歌单。
    again, imported_again, _errors = library.import_folder(folder)
    assert again.id == playlist.id
    assert len(imported_again) == 2
    assert len(repo.list_playlist_tracks(playlist.id)) == 2

    assert repo.rename_playlist(playlist.id, "Renamed Album")
    assert repo.get_playlist(playlist.id).name == "Renamed Album"

    manual = repo.create_playlist("Favorites")
    assert not repo.rename_playlist(playlist.id, "Favorites")
    repo.add_tracks_to_playlist(manual.id, [imported[0].id])
    repo.add_tracks_to_playlist(manual.id, [imported[0].id, imported[1].id])
    assert repo.playlist_track_ids(manual.id) == [imported[0].id, imported[1].id]
    repo.remove_track_from_playlist(manual.id, imported[0].id)
    assert repo.playlist_track_ids(manual.id) == [imported[1].id]
    repo.delete_playlist(manual.id)
    assert repo.get_playlist(manual.id) is None
    repo.close()


def test_old_tracks_table_gets_favorite_column(tmp_path: Path) -> None:
    import sqlite3

    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    connection = sqlite3.connect(paths.db_path)
    connection.execute(
        """
        CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            artist TEXT NOT NULL DEFAULT '',
            album TEXT NOT NULL DEFAULT '',
            path TEXT NOT NULL,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            sample_rate INTEGER NOT NULL DEFAULT 0,
            channels INTEGER NOT NULL DEFAULT 0,
            codec TEXT NOT NULL DEFAULT '',
            cover_id INTEGER,
            added_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    connection.commit()
    connection.close()

    repo = Repository(paths.db_path)
    columns = {
        row["name"]
        for row in repo.connection.execute("PRAGMA table_info(tracks)").fetchall()
    }
    assert "favorite" in columns
    repo.close()
