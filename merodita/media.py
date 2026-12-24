"""歌曲标签与内嵌封面的读取。使用 MIT 许可的 tinytag。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import soundfile as sf
from tinytag import TinyTag

from .images import ImageAssetError, inspect_image_bytes


class TrackImportError(ValueError):
    pass


@dataclass
class TrackMetadata:
    title: str
    artist: str
    album: str
    duration_ms: int
    sample_rate: int
    channels: int
    codec: str
    cover_bytes: bytes | None = None
    cover_name: str = ""


def _embedded_cover(tag) -> tuple[bytes | None, str]:
    images = getattr(tag, "images", None)
    if images is None:
        return None, ""
    for attribute in ("front_cover", "any"):
        image = getattr(images, attribute, None)
        data = getattr(image, "data", None) if image is not None else None
        if data:
            return bytes(data), "内嵌封面"
    return None, ""


def _folder_cover(path: Path) -> tuple[bytes | None, str]:
    directory = path.parent
    try:
        files = {item.name.lower(): item for item in directory.iterdir() if item.is_file()}
    except OSError:
        return None, ""
    preferred = [
        "cover",
        "folder",
        "front",
        "album",
        "artwork",
        path.stem.lower(),
    ]
    extensions = (".jpg", ".jpeg", ".png", ".webp")
    for stem in preferred:
        for suffix in extensions:
            candidate = files.get(stem + suffix)
            if candidate is not None:
                try:
                    data = candidate.read_bytes()
                    inspect_image_bytes(data)
                    return data, f"文件夹封面：{candidate.name}"
                except (OSError, ImageAssetError):
                    continue
    return None, ""


def read_track_metadata(path: Path | str) -> TrackMetadata:
    path = Path(path)
    if not path.exists():
        raise TrackImportError(f"找不到歌曲文件：{path.name}")

    try:
        tag = TinyTag.get(path, tags=True, duration=True, image=True)
    except Exception as exc:
        raise TrackImportError(f"读取歌曲标签失败：{path.name}") from exc
    if tag is None:
        raise TrackImportError(f"无法识别音频格式：{path.name}")

    title = str(getattr(tag, "title", "") or "").strip() or path.stem
    artist = str(getattr(tag, "artist", "") or "").strip()
    album = str(getattr(tag, "album", "") or "").strip()

    try:
        duration_ms = int(round(float(getattr(tag, "duration", 0) or 0) * 1000.0))
    except (TypeError, ValueError):
        duration_ms = 0
    try:
        sample_rate = int(getattr(tag, "samplerate", 0) or 0)
    except (TypeError, ValueError):
        sample_rate = 0
    try:
        channels = int(getattr(tag, "channels", 0) or 0)
    except (TypeError, ValueError):
        channels = 0

    if duration_ms <= 0 or sample_rate <= 0 or channels <= 0:
        try:
            sound_info = sf.info(str(path))
            if duration_ms <= 0:
                duration_ms = int(
                    round(sound_info.frames / sound_info.samplerate * 1000.0)
                )
            sample_rate = sample_rate or int(sound_info.samplerate)
            channels = channels or int(sound_info.channels)
        except Exception:
            pass

    if duration_ms <= 0:
        raise TrackImportError(f"无法读取歌曲时长：{path.name}")
    if sample_rate <= 0 or channels <= 0:
        raise TrackImportError(f"无法识别歌曲格式：{path.name}")
    if channels > 2:
        raise TrackImportError("当前版本只支持单声道或双声道歌曲")

    cover_bytes, cover_name = _embedded_cover(tag)
    if cover_bytes is not None:
        try:
            inspect_image_bytes(cover_bytes)
        except ImageAssetError:
            cover_bytes, cover_name = None, ""
    if cover_bytes is None:
        cover_bytes, cover_name = _folder_cover(path)

    codec = path.suffix.lstrip(".").upper() or "AUDIO"
    return TrackMetadata(
        title=title,
        artist=artist,
        album=album,
        duration_ms=max(1, duration_ms),
        sample_rate=sample_rate,
        channels=channels,
        codec=codec,
        cover_bytes=cover_bytes,
        cover_name=cover_name,
    )
