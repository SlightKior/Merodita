"""Missing-cover fallback image, stored in the writable data directory."""

from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image

from .paths import AppPaths, package_asset

DEFAULT_COVER_FILENAME = "default_cover.png"


def default_cover_path(paths: AppPaths) -> Path:
    return paths.root / DEFAULT_COVER_FILENAME


def ensure_default_cover(paths: AppPaths) -> Path | None:
    """Create the editable default-cover file from the bundled artwork."""
    target = default_cover_path(paths)
    if target.is_file():
        return target
    source = package_asset("default_cover.png")
    if not source.is_file():
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


def set_default_cover(paths: AppPaths, source: Path | str) -> Path:
    """Copy a user-supplied image into the managed default-cover file."""
    target = default_cover_path(paths)
    with Image.open(source) as image:
        image.load()
        converted = image.convert("RGB")
        # Keep memory and rendering cost reasonable while preserving enough detail.
        converted.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        temporary = target.with_suffix(".tmp.png")
        converted.save(temporary, format="PNG", optimize=True)
    temporary.replace(target)
    return target
