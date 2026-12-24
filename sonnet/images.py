"""图片素材检查与保存。"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, UnidentifiedImageError


class ImageAssetError(ValueError):
    pass


@dataclass
class ImageInfo:
    width: int
    height: int
    format: str
    extension: str
    has_alpha: bool
    sha256: str


_FORMAT_EXTENSIONS = {
    "PNG": ".png",
    "WEBP": ".webp",
    "JPEG": ".jpg",
    "JPG": ".jpg",
    "GIF": ".gif",
    "BMP": ".bmp",
}


def inspect_image_bytes(data: bytes) -> ImageInfo:
    if not data:
        raise ImageAssetError("图片数据为空")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            width, height = image.size
            image_format = (image.format or "PNG").upper()
            has_alpha = False
            if image.mode in ("RGBA", "LA"):
                alpha = image.getchannel("A")
                has_alpha = alpha.getextrema()[0] < 255
            elif image.mode == "P" and "transparency" in image.info:
                rgba = image.convert("RGBA")
                has_alpha = rgba.getchannel("A").getextrema()[0] < 255
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageAssetError("无法识别图片文件") from exc
    if width <= 0 or height <= 0:
        raise ImageAssetError("图片尺寸无效")
    extension = _FORMAT_EXTENSIONS.get(image_format, ".png")
    digest = hashlib.sha256(data).hexdigest()
    return ImageInfo(width, height, image_format, extension, has_alpha, digest)


def save_image_asset(data: bytes, directory: Path, info: ImageInfo) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{info.sha256[:24]}{info.extension}"
    path = directory / filename
    if not path.exists():
        path.write_bytes(data)
    return path


def read_image_file(path: Path | str) -> tuple[bytes, ImageInfo]:
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ImageAssetError(f"读取图片失败：{path.name}") from exc
    return data, inspect_image_bytes(data)
