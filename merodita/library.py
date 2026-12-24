"""素材入库服务。"""

from __future__ import annotations

import uuid
from pathlib import Path

from .curves import CurveError, parse_curve_file, write_canonical
from .db import Repository
from .images import (
    ImageAssetError,
    inspect_image_bytes,
    read_image_file,
    save_image_asset,
)
from .media import TrackImportError, read_track_metadata
from .models import Cover, Headphone, Photo, Playlist, Track
from .paths import AppPaths


class LibraryService:
    def __init__(self, repository: Repository, paths: AppPaths) -> None:
        self.repository = repository
        self.paths = paths

    # 曲线

    def import_curve(
        self,
        path: Path | str,
        *,
        name: str | None = None,
        measurement_source: str = "",
        notes: str = "",
    ) -> Headphone:
        path = Path(path)
        parsed = parse_curve_file(path)
        filename = f"{uuid.uuid4().hex[:20]}.csv"
        canonical_path = self.paths.curves_dir / filename
        write_canonical(parsed.curve, canonical_path)
        curve_name = (name or path.stem).strip() or path.stem
        return self.repository.add_headphone(
            name=curve_name,
            curve_path=canonical_path,
            point_count=len(parsed.curve),
            f_min=parsed.curve.f_min,
            f_max=parsed.curve.f_max,
            measurement_source=measurement_source.strip(),
            notes=notes.strip(),
        )

    def delete_headphone(self, headphone_id: int) -> None:
        curve_path = self.repository.delete_headphone(headphone_id)
        if curve_path is not None:
            curve_path.unlink(missing_ok=True)

    # 图片

    def import_photo(self, path: Path | str, *, name: str | None = None) -> Photo:
        source = Path(path)
        data, info = read_image_file(source)
        stored = save_image_asset(data, self.paths.photos_dir, info)
        return self.repository.add_photo(
            path=stored,
            name=(name or source.stem).strip() or source.stem,
            width=info.width,
            height=info.height,
            has_alpha=info.has_alpha,
            sha256=info.sha256,
        )

    def import_photo_bytes(self, data: bytes, name: str) -> Photo:
        info = inspect_image_bytes(data)
        stored = save_image_asset(data, self.paths.photos_dir, info)
        return self.repository.add_photo(
            path=stored,
            name=name,
            width=info.width,
            height=info.height,
            has_alpha=info.has_alpha,
            sha256=info.sha256,
        )

    def delete_photo(self, photo_id: int) -> None:
        path = self.repository.delete_photo(photo_id)
        if path is not None:
            path.unlink(missing_ok=True)

    # 封面

    def import_cover(self, path: Path | str, *, name: str | None = None) -> Cover:
        source = Path(path)
        data, info = read_image_file(source)
        stored = save_image_asset(data, self.paths.covers_dir, info)
        return self.repository.add_cover(
            path=stored,
            name=(name or source.stem).strip() or source.stem,
            width=info.width,
            height=info.height,
            sha256=info.sha256,
        )

    def import_cover_bytes(self, data: bytes, name: str) -> Cover:
        info = inspect_image_bytes(data)
        stored = save_image_asset(data, self.paths.covers_dir, info)
        return self.repository.add_cover(
            path=stored,
            name=name,
            width=info.width,
            height=info.height,
            sha256=info.sha256,
        )

    def delete_cover(self, cover_id: int) -> None:
        path = self.repository.delete_cover(cover_id)
        if path is not None:
            path.unlink(missing_ok=True)

    # 曲目

    def import_track(self, path: Path | str) -> Track:
        path = Path(path)
        existing = self.repository.find_track_by_path(path)
        if existing is not None:
            return existing
        metadata = read_track_metadata(path)
        cover_id = None
        if metadata.cover_bytes:
            try:
                cover = self.import_cover_bytes(metadata.cover_bytes, metadata.title)
                cover_id = cover.id
            except ImageAssetError:
                cover_id = None
        return self.repository.add_track(
            path=path,
            title=metadata.title,
            artist=metadata.artist,
            album=metadata.album,
            duration_ms=metadata.duration_ms,
            sample_rate=metadata.sample_rate,
            channels=metadata.channels,
            codec=metadata.codec,
            cover_id=cover_id,
        )

    def delete_track(self, track_id: int) -> None:
        self.repository.delete_track(track_id)

    def import_folder(
        self, folder: Path | str
    ) -> tuple[Playlist, list[Track], list[str]]:
        """递归读取文件夹里的 FLAC/MP3，并自动建立同名歌单。"""
        folder = Path(folder)
        if not folder.is_dir():
            raise TrackImportError(f"不是文件夹：{folder}")
        files = sorted(
            path
            for path in folder.rglob("*")
            if path.is_file() and path.suffix.lower() in {".flac", ".mp3"}
        )
        if not files:
            raise TrackImportError("文件夹里没有找到 FLAC 或 MP3 文件")
        errors: list[str] = []
        tracks: list[Track] = []
        for path in files:
            try:
                tracks.append(self.import_track(path))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{path.name}：{exc}")
        name = folder.name.strip() or "未命名歌单"
        playlist = self.repository.get_or_create_playlist(name)
        self.repository.add_tracks_to_playlist(playlist.id, [track.id for track in tracks])
        return playlist, tracks, errors

    def set_track_cover_from_file(self, track_id: int, path: Path | str) -> Track:
        cover = self.import_cover(path)
        self.repository.set_track_cover(track_id, cover.id)
        track = self.repository.get_track(track_id)
        assert track is not None
        return track

    def set_track_cover(self, track_id: int, cover_id: int) -> Track:
        self.repository.set_track_cover(track_id, cover_id)
        track = self.repository.get_track(track_id)
        assert track is not None
        return track

    def ensure_scene(self, track: Track, source_id: int | None, target_id: int | None):
        return self.repository.ensure_scene(
            track.id, track.duration_ms, source_id=source_id, target_id=target_id
        )


__all__ = [
    "CurveError",
    "TrackImportError",
    "LibraryService",
]
