"""QSvgRenderer-backed device artwork with logical-size DPR caching."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget

from .theme import COLORS

logger = logging.getLogger(__name__)

ARTWORK_WIDTH = 120
ARTWORK_HEIGHT = 80
_RENDERERS: dict[str, QSvgRenderer | None] = {}
_PIXMAP_CACHE: dict[tuple[str, int, int, float], QPixmap] = {}
_WARNED: set[str] = set()


def clear_artwork_cache() -> None:
    _RENDERERS.clear()
    _PIXMAP_CACHE.clear()
    _WARNED.clear()


def _renderer_for(path: Path) -> QSvgRenderer | None:
    key = str(path)
    if key in _RENDERERS:
        return _RENDERERS[key]
    if not path.is_file():
        if key not in _WARNED:
            logger.warning("器材 SVG 缺失：%s", path)
            _WARNED.add(key)
        _RENDERERS[key] = None
        return None
    renderer = QSvgRenderer(str(path))
    if not renderer.isValid():
        if key not in _WARNED:
            logger.warning("器材 SVG 无法加载：%s", path)
            _WARNED.add(key)
        renderer = None
    _RENDERERS[key] = renderer
    return renderer


def artwork_pixmap(
    path: Path | str,
    width: int = ARTWORK_WIDTH,
    height: int = ARTWORK_HEIGHT,
    device_pixel_ratio: float = 1.0,
) -> QPixmap | None:
    """Return a cached transparent pixmap rendered at a given DPR."""

    target = Path(path)
    ratio = max(1.0, float(device_pixel_ratio))
    key = (str(target), int(width), int(height), round(ratio, 4))
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached
    renderer = _renderer_for(target)
    if renderer is None:
        return None
    width = max(1, int(width))
    height = max(1, int(height))
    pixel_width = max(1, int(round(width * ratio)))
    pixel_height = max(1, int(round(height * ratio)))
    pixmap = QPixmap(pixel_width, pixel_height)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(ratio)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # The supplied SVG viewBox is 192x128 (3:2).  Preserve that ratio and
        # never stretch it to a widget's aspect ratio.
        aspect = 2.0 / 3.0
        target_width = float(width)
        target_height = target_width * aspect
        if target_height > height:
            target_height = float(height)
            target_width = target_height / aspect
        rect = QRectF(
            (width - target_width) / 2.0,
            (height - target_height) / 2.0,
            target_width,
            target_height,
        )
        renderer.render(painter, rect)
    finally:
        painter.end()
    _PIXMAP_CACHE[key] = pixmap
    return pixmap


def artwork_cache_info() -> dict[str, int]:
    return {
        "renderers": len(_RENDERERS),
        "pixmaps": len(_PIXMAP_CACHE),
    }


class DeviceArtwork(QWidget):
    """Transparent 3:2 SVG artwork widget with DPR-aware pixmap cache."""

    def __init__(
        self,
        asset_path: Path | str,
        fallback_text: str = "",
        parent: QWidget | None = None,
        *,
        width: int = ARTWORK_WIDTH,
        height: int = ARTWORK_HEIGHT,
    ) -> None:
        super().__init__(parent)
        self._asset_path = Path(asset_path)
        self._fallback_text = fallback_text or self._asset_path.name
        self._logical_size = QSize(width, height)
        self.setObjectName("DeviceArtwork")
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_artwork(self, asset_path: Path | str, fallback_text: str = "") -> None:
        self._asset_path = Path(asset_path)
        self._fallback_text = fallback_text or self._asset_path.name
        self.update()

    def sizeHint(self) -> QSize:
        return self._logical_size

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pixmap = artwork_pixmap(
                self._asset_path,
                self._logical_size.width(),
                self._logical_size.height(),
                self.devicePixelRatioF(),
            )
            if pixmap is not None:
                painter.drawPixmap(0, 0, pixmap)
                return

            # Missing/invalid SVG: native-text fallback only.  No emoji and no
            # substitute picture is generated.
            rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
            painter.setPen(QColor(COLORS.get("text_muted", "#888888")))
            painter.drawRoundedRect(rect, 10, 10)
            painter.drawText(
                rect.adjusted(8, 8, -8, -8),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "素材缺失\n" + self._fallback_text,
            )
        finally:
            painter.end()
