"""Reusable, interruptible album-cover / lyrics motion for Merodita 4.4.1.

The animation is a single transient Qt child layer.  Endpoint scenes are
captured lazily into pixmaps when a transition first starts; frames only
composite those cached layers plus one shared cover pixmap.  Nothing is
decoded or laid out again per frame.  Returning or pressing Esc simply
reverses the same timeline from its current phase, so there is no restart
flash or duplicate cover.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
    QRegion,
)
from PySide6.QtWidgets import QWidget

from .theme import COLORS

# Timing contract (milliseconds, logical pixels).
STANDARD_ENTER_MS = 420
STANDARD_EXIT_MS = 360
IMMERSIVE_ENTER_MS = 420
IMMERSIVE_EXIT_MS = 360
COMPACT_MS = 320
OLD_CONTENT_FADE_MS = 180
BACKGROUND_FADE_MS = 360
LYRICS_DELAY_MS = 80
LYRICS_RISE_MS = 320
LYRICS_RISE_PX = 16.0
COMPACT_RISE_PX = 12.0
COMPACT_SHRINK = 0.04

# "流光": a soft diagonal light band that follows the shared cover.
SHEEN_PEAK_ALPHA = 74.0
SHEEN_BAND_FRACTION = 0.23

# The themed window gradient is independent of the lyrics/cover content.  It is
# captured on demand and reused across transitions until theme/size changes.
_BACKDROP_CACHE: dict[tuple, QPixmap] = {}


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def ease_out_cubic(value: float) -> float:
    value = _clamp01(value)
    return 1.0 - (1.0 - value) ** 3


MOTION_STYLES = {
    "sheen": ("流光", 420),
    "dissolve": ("柔映", 360),
    "rise": ("漫升", 400),
    "curtain": ("侧幕", 420),
    "focus": ("聚焦", 440),
    "page": ("翻页", 450),
}


def full_duration_ms(mode: str, target: int, style: str = "sheen") -> int:
    """target 1 = album -> lyrics, target 0 = lyrics -> album."""
    if style != "sheen":
        return MOTION_STYLES[style][1]
    if mode == "compact":
        return COMPACT_MS
    return STANDARD_ENTER_MS if target == 1 else STANDARD_EXIT_MS


@dataclass(frozen=True)
class MotionChannels:
    cover: float
    album_alpha: float
    background_alpha: float
    foreground_alpha: float
    foreground_offset: float
    cover_scale: float
    sheen: float
    horizontal: float = 0.0
    reveal: float = 1.0
    compression: float = 1.0
    shade: float = 0.0
    foreground_scale: float = 1.0


def motion_channels(mode: str, phase: float, style: str = "sheen") -> MotionChannels:
    """Map one canonical phase (0 = album, 1 = lyrics) to visual channels.

    The full forward run is 420 ms (compact 320 ms); the return is the same
    path traversed from the current phase toward zero.  This is what makes an
    interruption byte-for-byte continuous at the instant it changes target.
    """

    u = _clamp01(phase)
    if style != "sheen":
        t = u * u * (3.0 - 2.0 * u)
        arc = 4.0 * t * (1.0 - t)
        compact = mode == "compact"
        if style == "dissolve":
            return MotionChannels(t, 1-t, t, t, 0, 1, 0)
        if style == "rise":
            return MotionChannels(t, 1-t, t, t, (1-t) * (38 if compact else 88), 1, 0)
        if style == "curtain":
            return MotionChannels(t, 1-t, t, t, 0, 1, 0, (1-t)*42, t)
        if style == "focus":
            return MotionChannels(t, 1-t, t, t, (1-t)*9, 1+0.07*arc, 0,
                                  foreground_scale=1-0.11*arc)
        if style == "page":
            return MotionChannels(t, 1-t, t, t, 0, 1, 0,
                                  compression=1-0.32*arc, shade=0.22*arc)
    if mode == "compact":
        eased = ease_out_cubic(u)
        return MotionChannels(
            cover=eased,
            album_alpha=1.0 - eased,
            background_alpha=0.0,
            foreground_alpha=eased,
            foreground_offset=(1.0 - eased) * COMPACT_RISE_PX,
            cover_scale=1.0 - COMPACT_SHRINK * eased,
            sheen=math.sin(math.pi * u) ** 0.8 if 0.0 < u < 1.0 else 0.0,
        )

    total = float(STANDARD_ENTER_MS)
    old_u = OLD_CONTENT_FADE_MS / total
    bg_u = BACKGROUND_FADE_MS / total
    delay_u = LYRICS_DELAY_MS / total
    lyrics_end_u = (LYRICS_DELAY_MS + LYRICS_RISE_MS) / total
    album_alpha = 1.0 - ease_out_cubic(_clamp01(u / old_u))
    background_alpha = ease_out_cubic(_clamp01(u / bg_u))
    foreground = ease_out_cubic(
        _clamp01((u - delay_u) / (lyrics_end_u - delay_u))
    )
    return MotionChannels(
        cover=ease_out_cubic(u),
        album_alpha=album_alpha,
        background_alpha=background_alpha,
        foreground_alpha=foreground,
        foreground_offset=(1.0 - foreground) * LYRICS_RISE_PX,
        cover_scale=1.0,
        sheen=math.sin(math.pi * u) ** 0.8 if 0.0 < u < 1.0 else 0.0,
    )


def lerp_rect(first: QRectF, second: QRectF, amount: float) -> QRectF:
    t = _clamp01(amount)
    return QRectF(
        first.x() + (second.x() - first.x()) * t,
        first.y() + (second.y() - first.y()) * t,
        first.width() + (second.width() - first.width()) * t,
        first.height() + (second.height() - first.height()) * t,
    )


def _rect_in_window(widget: QWidget, host: QWidget, rect: QRectF) -> QRectF:
    origin = widget.mapTo(host, QPoint(0, 0))
    return rect.translated(float(origin.x()), float(origin.y()))


def render_widget_layer(widget: QWidget) -> QImage:
    """Render a widget on a transparent surface (children only; no palette fill)."""

    ratio = widget.devicePixelRatioF()
    width = max(1, int(round(widget.width() * ratio)))
    height = max(1, int(round(widget.height() * ratio)))
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    widget.render(
        painter,
        QPoint(0, 0),
        QRegion(),
        QWidget.RenderFlag.DrawChildren,
    )
    painter.end()
    return image


def _as_pixmap(image: QImage) -> QPixmap:
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(image.devicePixelRatio())
    return pixmap


def _patch_card_without_cover(layer: QImage, card: QWidget, local_pos: QPoint) -> None:
    base = card.render_transition_base()
    painter = QPainter(layer)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    painter.drawImage(QPointF(local_pos.x(), local_pos.y()), base)
    painter.end()


def _clear_transparent(widget: QWidget) -> tuple[QImage, QPainter]:
    ratio = widget.devicePixelRatioF()
    width = max(1, int(round(widget.width() * ratio)))
    height = max(1, int(round(widget.height() * ratio)))
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    return image, painter


def _draw_widget_children(painter: QPainter, widget: QWidget, pos: QPoint) -> None:
    widget.render(
        painter,
        pos,
        QRegion(),
        QWidget.RenderFlag.DrawChildren,
    )


def render_view_foreground(view: QWidget, *, include_return_button: bool = True) -> QImage:
    image, painter = _clear_transparent(view)
    view.paint_transition_foreground(painter)
    if include_return_button:
        button = view.return_button
        button_image = render_widget_layer(button)
        painter.drawImage(QPointF(button.x(), button.y()), button_image)
    painter.end()
    return image


def render_immersive_foreground(page: QWidget) -> QImage:
    image, painter = _clear_transparent(page)
    view = page.view
    view_image = render_view_foreground(view)
    view_pos = view.mapTo(page, QPoint(0, 0))
    painter.drawImage(QPointF(view_pos.x(), view_pos.y()), view_image)
    for button in (page.prev_button, page.play_button, page.next_button, page.favorite,
                   page.time, page.progress, page.mute, page.volume, page.queue, page.settings):
        button_image = render_widget_layer(button)
        position = button.mapTo(page, QPoint(0, 0))
        painter.drawImage(QPointF(position.x(), position.y()), button_image)
    painter.end()
    return image


def render_surface_backdrop(host: QWidget, region: QRect) -> QPixmap:
    """Capture the themed PlayerSurface gradient so old content can fade alone."""

    if hasattr(host, "wallpaper"):
        background = QPixmap(region.size() * host.devicePixelRatioF())
        background.setDevicePixelRatio(host.devicePixelRatioF())
        painter = QPainter(background)
        painter.translate(-region.topLeft())
        host.wallpaper.draw(painter)
        painter.end()
        return background

    key = (
        host.width(),
        host.height(),
        round(host.devicePixelRatioF(), 3),
        region.getRect(),
        tuple(sorted(COLORS.items())),
    )
    cached = _BACKDROP_CACHE.get(key)
    if cached is not None:
        return QPixmap(cached)
    surface = QWidget()
    surface.setObjectName("PlayerSurface")
    surface.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    surface.resize(host.size())
    surface.ensurePolished()
    ratio = host.devicePixelRatioF()
    image, painter = _clear_transparent(surface)
    painter.fillRect(surface.rect(), QColor(COLORS['paper']))
    surface.render(painter, QPoint(0, 0))
    painter.end()
    crop = QRect(
        int(round(region.x() * ratio)),
        int(round(region.y() * ratio)),
        max(1, int(round(region.width() * ratio))),
        max(1, int(round(region.height() * ratio))),
    )
    cropped = image.copy(crop)
    cropped.setDevicePixelRatio(ratio)
    pixmap = _as_pixmap(cropped)
    if len(_BACKDROP_CACHE) >= 12:
        _BACKDROP_CACHE.pop(next(iter(_BACKDROP_CACHE)))
    _BACKDROP_CACHE[key] = QPixmap(pixmap)
    return pixmap


@dataclass
class AlbumCapture:
    layer: QPixmap
    origin: QPoint
    cover_from: QRectF | None
    cover_from_radius: float
    cover_pixmap: QPixmap | None


@dataclass
class LyricsCapture:
    foreground: QPixmap
    foreground_origin: QPoint
    background: QPixmap | None
    background_origin: QPoint
    revision: object


@dataclass
class CoverMotionPlan:
    mode: str
    window_size: QSize
    region: QRect
    backdrop: QPixmap
    album_layer: QPixmap
    album_origin: QPoint
    cover: QPixmap | None
    cover_from: QRectF
    cover_to: QRectF | None
    cover_from_radius: float
    cover_to_radius: float
    lyrics_fg: QPixmap | None
    lyrics_fg_origin: QPoint
    lyrics_bg: QPixmap | None
    lyrics_bg_origin: QPoint
    style: str = "sheen"
    lyrics_revision: object = None
    live_lyrics_revision: Callable[[], object] | None = None
    refresh_live_lyrics: Callable[[], QPixmap] | None = None


def _window_rect(widget: QWidget, host: QWidget) -> QRect:
    origin = widget.mapTo(host, QPoint(0, 0))
    return QRect(origin.x(), origin.y(), widget.width(), widget.height())


def capture_cover_motion_endpoint(
    host: QWidget, mode: str, endpoint: str
) -> AlbumCapture | LyricsCapture:
    """Capture one settled endpoint while it is the live, laid-out page."""

    if endpoint == "album":
        card = host.album_tile.card
        cover_from: QRectF | None = None
        cover_from_radius = 0.0
        cover_pixmap = card.cover_pixmap()
        cover_info = card.cover_artwork_rect()
        if cover_info is not None and cover_pixmap is not None and not cover_pixmap.isNull():
            local_rect, radius = cover_info
            cover_from = _rect_in_window(card, host, local_rect)
            cover_from_radius = float(radius)
        else:
            cover_pixmap = None

        def album_result(layer_image: QImage, origin: QPoint) -> AlbumCapture:
            return AlbumCapture(
                _as_pixmap(layer_image),
                origin,
                cover_from,
                cover_from_radius,
                cover_pixmap,
            )

        if mode == "compact":
            tile = host.album_tile
            image = render_widget_layer(tile)
            _patch_card_without_cover(image, card, card.mapTo(tile, QPoint(0, 0)))
            return album_result(image, tile.mapTo(host, QPoint(0, 0)))
        if mode == "standard":
            tiles = host._stage_tiles
            image = render_widget_layer(tiles)
            _patch_card_without_cover(image, card, card.mapTo(tiles, QPoint(0, 0)))
            return album_result(image, tiles.mapTo(host, QPoint(0, 0)))
        # immersive: the old player page fills the future full-window region.
        image, painter = _clear_transparent(host)
        for part in (host.topbar, host.player_page):
            part_image = render_widget_layer(part)
            position = part.mapTo(host, QPoint(0, 0))
            painter.drawImage(QPointF(position.x(), position.y()), part_image)
        painter.end()
        _patch_card_without_cover(image, card, card.mapTo(host, QPoint(0, 0)))
        return album_result(image, QPoint(0, 0))

    if mode == "compact":
        tile = host.lyrics_narrow
        image = render_widget_layer(tile)
        ring = host.lyrics_narrow.view.transition_revision()
        return LyricsCapture(
            _as_pixmap(image),
            tile.mapTo(host, QPoint(0, 0)),
            None,
            QPoint(0, 0),
            ring,
        )
    if mode == "standard":
        view = host.lyrics_view
        background = render_view_surface_background(view)
        foreground = render_view_foreground(view)
        return LyricsCapture(
            _as_pixmap(foreground),
            view.mapTo(host, QPoint(0, 0)),
            _as_pixmap(background),
            view.mapTo(host, QPoint(0, 0)),
            view.transition_revision(),
        )
    page = host.immersive_page
    view = page.view
    background = render_view_surface_background(view)
    foreground = render_immersive_foreground(page)
    ring = (view.transition_revision(), bool(host.player.playing))
    return LyricsCapture(
        _as_pixmap(foreground),
        page.mapTo(host, QPoint(0, 0)),
        _as_pixmap(background),
        view.mapTo(host, QPoint(0, 0)),
        ring,
    )


def render_view_surface_background(view: QWidget) -> QImage:
    image, painter = _clear_transparent(view)
    view.paint_transition_background(painter)
    painter.end()
    return image


def live_lyrics_revision(host: QWidget, mode: str) -> object:
    if mode == "compact":
        return host.lyrics_narrow.view.transition_revision()
    if mode == "standard":
        return host.lyrics_view.transition_revision()
    page = host.immersive_page
    return (page.view.transition_revision(), bool(host.player.playing))


def refresh_live_lyrics_snapshot(host: QWidget, mode: str) -> QPixmap:
    if mode == "compact":
        return _as_pixmap(render_widget_layer(host.lyrics_narrow))
    if mode == "standard":
        return _as_pixmap(render_view_foreground(host.lyrics_view))
    page = host.immersive_page
    return _as_pixmap(render_immersive_foreground(page))


def make_cover_motion_plan(
    host: QWidget,
    mode: str,
    album: AlbumCapture,
    lyrics: LyricsCapture,
) -> CoverMotionPlan:
    window_size = host.size()
    if mode == "compact":
        region = _window_rect(host.album_stack, host)
    elif mode == "standard":
        region = _window_rect(host.stage_stack, host)
    else:
        region = QRect(0, 0, window_size.width(), window_size.height())

    backdrop = render_surface_backdrop(host, region)
    plan = CoverMotionPlan(
        mode=mode,
        window_size=window_size,
        region=region,
        backdrop=backdrop,
        album_layer=album.layer,
        album_origin=album.origin,
        cover=None,
        cover_from=QRectF(),
        cover_to=None,
        cover_from_radius=0.0,
        cover_to_radius=0.0,
        lyrics_fg=lyrics.foreground,
        lyrics_fg_origin=lyrics.foreground_origin,
        lyrics_bg=lyrics.background,
        lyrics_bg_origin=lyrics.background_origin,
        lyrics_revision=lyrics.revision,
        live_lyrics_revision=lambda: live_lyrics_revision(host, mode),
        refresh_live_lyrics=lambda: refresh_live_lyrics_snapshot(host, mode),
    )
    if album.cover_from is not None and album.cover_pixmap is not None:
        plan.cover = album.cover_pixmap
        plan.cover_from = album.cover_from
        plan.cover_from_radius = album.cover_from_radius
        if mode != "compact":
            view = host.lyrics_view if mode == "standard" else host.immersive_page.view
            target = view.transition_artwork_rect()
            if target is not None and view._cover is not None:
                plan.cover = view._cover
                plan.cover_to = _rect_in_window(view, host, target)
                plan.cover_to_radius = float(view.transition_artwork_radius())
            else:
                plan.cover = None
                plan.cover_to = None
    return plan


def _draw_sheen(
    painter: QPainter, rect: QRectF, radius: float, progress: float, strength: float
) -> None:
    if strength <= 0.001 or rect.width() <= 1.0 or rect.height() <= 1.0:
        return
    width = rect.width()
    height = rect.height()
    band = max(12.0, width * SHEEN_BAND_FRACTION)
    travel = width + 2.4 * band
    center_x = rect.left() - 1.2 * band + travel * _clamp01(progress)
    painter.save()
    clip = QPainterPath()
    corner = max(0.0, min(radius, width / 2.0, height / 2.0))
    clip.addRoundedRect(rect, corner, corner)
    painter.setClipPath(clip)
    # A wide soft glow with a narrower bright core.  Both drift diagonally.
    for scale, peak, offset in ((1.0, 0.52, 0.0), (0.30, 1.0, 0.035)):
        core = band * scale
        cx = center_x + offset * width
        gradient = QLinearGradient(
            cx - core, rect.top() - core * 0.35, cx + core, rect.bottom() + core * 0.35
        )
        alpha = int(max(0.0, min(255.0, SHEEN_PEAK_ALPHA * peak * strength)))
        gradient.setColorAt(0.0, QColor(255, 255, 255, 0))
        gradient.setColorAt(0.5, QColor(255, 255, 255, alpha))
        gradient.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(rect, gradient)
    painter.restore()


def _draw_cover(
    painter: QPainter,
    pixmap: QPixmap,
    rect: QRectF,
    radius: float,
    opacity: float,
    sheen_progress: float,
    sheen_strength: float,
    shade_strength: float = 0.0,
) -> None:
    if opacity <= 0.001 or rect.width() <= 0.5 or rect.height() <= 0.5:
        return
    source_w = float(pixmap.width())
    source_h = float(pixmap.height())
    if source_w <= 0.0 or source_h <= 0.0:
        return
    target_aspect = rect.width() / rect.height()
    source_aspect = source_w / source_h
    if source_aspect > target_aspect:
        crop_w = source_h * target_aspect
        crop_h = source_h
    else:
        crop_w = source_w
        crop_h = source_w / target_aspect
    source = QRectF(
        (source_w - crop_w) / 2.0,
        (source_h - crop_h) / 2.0,
        crop_w,
        crop_h,
    )
    painter.save()
    painter.setOpacity(_clamp01(opacity))
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    clip = QPainterPath()
    corner = max(0.0, min(radius, rect.width() / 2.0, rect.height() / 2.0))
    clip.addRoundedRect(rect, corner, corner)
    painter.setClipPath(clip)
    painter.drawPixmap(rect, pixmap, source)
    if shade_strength:
        gradient = QLinearGradient(rect.topLeft(), rect.topRight())
        gradient.setColorAt(0, QColor(255, 255, 255, round(100 * shade_strength)))
        gradient.setColorAt(1, QColor(0, 0, 0, round(255 * shade_strength)))
        painter.fillRect(rect, gradient)
    if sheen_strength > 0.001:
        _draw_sheen(painter, rect, corner, sheen_progress, sheen_strength)
    painter.restore()


def _draw_lyrics_layer(painter, origin, pixmap, channels):
    painter.save()
    size = pixmap.deviceIndependentSize()
    bounds = QRectF(origin, size)
    if channels.reveal < 1.0:
        clip = QRectF(bounds)
        clip.setLeft(bounds.right() - bounds.width() * channels.reveal)
        painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
    if channels.compression < 1.0 or channels.foreground_scale < 1.0:
        center = bounds.center()
        painter.translate(center)
        painter.scale(channels.compression * channels.foreground_scale, channels.foreground_scale)
        painter.translate(-center)
    painter.drawPixmap(origin, pixmap)
    painter.restore()


class CoverMotionOverlay(QWidget):
    """One persistent transparent-for-input child layer owned by MainWindow."""

    finished = Signal(int)

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._host = host
        self.setObjectName("CoverMotionOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        # The backdrop covers the region, so frames need not repaint the
        # live page underneath the overlay (especially at high DPI).
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._plan: CoverMotionPlan | None = None
        self._last_plan: CoverMotionPlan | None = None
        self._active = False
        self._from_u = 0.0
        self._u = 0.0
        self._target = 1
        self._duration_ms = 0.0
        self._started = 0.0
        self._live_endpoint = 1
        self._paint_times: list[float] = []
        self._paint_intervals: list[float] = []
        self._last_paint_time: float | None = None
        self._last_lyrics_refresh = 0.0
        self._finish_count = 0
        self._cancel_count = 0
        self._last_finished_endpoint: int | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(12)
        self._timer.timeout.connect(self._on_tick)
        self.hide()

    # ----------------------------------------------------------- lifecycle

    @property
    def plan(self) -> CoverMotionPlan | None:
        return self._plan

    @property
    def active(self) -> bool:
        return self._active

    @property
    def target_endpoint(self) -> int:
        return self._target

    def reusable_plan(self, mode: str, window_size: QSize, endpoint: int) -> CoverMotionPlan | None:
        """Return the completed plan if it still describes this settled endpoint."""

        if self._active:
            return None
        plan = self._last_plan
        if plan is None:
            return None
        if plan.mode != mode or plan.window_size != window_size:
            return None
        if self._last_finished_endpoint != (1 if endpoint else 0):
            return None
        return plan

    def progress(self) -> float:
        return _clamp01(self._u)

    def _now(self) -> float:
        return time.perf_counter()

    def _advance_phase(self) -> None:
        if not self._active or self._duration_ms <= 0.0:
            return
        elapsed_ms = (self._now() - self._started) * 1000.0
        fraction = _clamp01(elapsed_ms / self._duration_ms)
        self._u = self._from_u + (self._target - self._from_u) * fraction

    def start(
        self,
        plan: CoverMotionPlan,
        target: int,
        *,
        duration_ms: int | None = None,
        requested_at: float | None = None,
    ) -> None:
        self._plan = plan
        self._active = True
        self._target = 1 if target else 0
        self._from_u = 0.0 if self._target == 1 else 1.0
        self._u = self._from_u
        self._duration_ms = float(
            duration_ms if duration_ms is not None else full_duration_ms(plan.mode, self._target, plan.style)
        )
        # Endpoint captures happen synchronously in the input handler.  Count
        # that preparation time as part of the requested motion, so a heavier
        # first capture cannot add its whole cost beyond the stated duration.
        self._started = self._now() if requested_at is None else float(requested_at)
        self._live_endpoint = self._target
        self._last_lyrics_refresh = self._now()
        self._paint_times = []
        self._paint_intervals = []
        self._last_paint_time = None
        self.setGeometry(plan.region)
        self.show()
        self.raise_()
        self.update()
        if self._duration_ms <= 0.0:
            self._finish()
        else:
            self._restart_tick_timer(self._duration_ms)

    def retarget(self, target: int, *, live_endpoint: int | None = None) -> bool:
        """Reverse from the current visual phase without rebuilding snapshots."""

        if not self._active or self._plan is None:
            return False
        target = 1 if target else 0
        if live_endpoint is not None:
            self._live_endpoint = 1 if live_endpoint else 0
        if target == self._target:
            return False
        # Reverse the last presented frame, excluding time spent capturing widgets.
        current = self._u
        self._from_u = current
        self._target = target
        self._duration_ms = float(full_duration_ms(self._plan.mode, target, self._plan.style)) * abs(target - current)
        self._started = self._now()
        self.show()
        self.raise_()
        self.update()
        if self._duration_ms <= 0.0:
            self._u = float(target)
            self._finish()
        else:
            self._restart_tick_timer(self._duration_ms)
        return True

    def _restart_tick_timer(self, remaining_ms: float) -> None:
        """Schedule the next paint, landing on the deadline instead of after it."""

        self._timer.start(max(1, int(math.ceil(min(12.0, remaining_ms)))))

    def set_live_endpoint(self, endpoint: int) -> None:
        self._live_endpoint = 1 if endpoint else 0

    def _finish(self) -> None:
        if not self._active:
            return
        plan = self._plan
        target = self._target
        self._u = float(target)
        self._active = False
        self._timer.stop()
        self.hide()
        self._last_plan = plan
        self._last_finished_endpoint = target
        self._plan = None
        self._finish_count += 1
        self.finished.emit(target)

    def cancel(self) -> None:
        was_active = self._active
        self._timer.stop()
        self._active = False
        self.hide()
        self._last_plan = None
        self._last_finished_endpoint = None
        self._plan = None
        if was_active:
            self._cancel_count += 1

    def _on_tick(self) -> None:
        if not self._active or self._plan is None:
            self._timer.stop()
            return
        elapsed_ms = (self._now() - self._started) * 1000.0
        if elapsed_ms >= self._duration_ms:
            self._finish()
            return
        self._advance_phase()
        self._maybe_refresh_live_lyrics()
        self.update()
        remaining_ms = self._duration_ms - elapsed_ms
        if remaining_ms < 12.0:
            # A fixed 12 ms cadence can overshoot a 320/360/420 ms deadline by
            # almost a whole frame.  Shorten only the final wait to meet it.
            self._restart_tick_timer(remaining_ms)

    def _maybe_refresh_live_lyrics(self) -> None:
        plan = self._plan
        if plan is None or self._live_endpoint != 1 or plan.refresh_live_lyrics is None:
            return
        now = self._now()
        if plan.live_lyrics_revision is None or now - self._last_lyrics_refresh < 0.048:
            return
        self._last_lyrics_refresh = now
        revision = plan.live_lyrics_revision()
        if revision != plan.lyrics_revision:
            plan.lyrics_revision = revision
            plan.lyrics_fg = plan.refresh_live_lyrics()

    # ------------------------------------------------------------ painting

    def _draw(self, painter: QPainter, plan: CoverMotionPlan, channels: MotionChannels) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.translate(-plan.region.x(), -plan.region.y())
        painter.setOpacity(1.0)
        wallpaper = getattr(self._host, "wallpaper", None)
        if wallpaper is not None:
            wallpaper.draw(painter)
            wallpaper.fade.draw(painter)
        else:
            painter.drawPixmap(plan.region.topLeft(), plan.backdrop)

        if channels.album_alpha > 0.001:
            painter.setOpacity(_clamp01(channels.album_alpha))
            painter.drawPixmap(plan.album_origin, plan.album_layer)
            painter.setOpacity(1.0)

        if plan.mode == "compact":
            if plan.cover is not None:
                scaled = QRectF(plan.cover_from)
                center = scaled.center()
                scale = channels.cover_scale
                scaled.setWidth(scaled.width() * scale * channels.compression)
                scaled.setHeight(scaled.height() * scale)
                scaled.moveCenter(center)
                _draw_cover(
                    painter,
                    plan.cover,
                    scaled,
                    plan.cover_from_radius * scale,
                    channels.album_alpha,
                    channels.cover,
                    channels.sheen,
                    channels.shade,
                )
            if plan.lyrics_fg is not None and channels.foreground_alpha > 0.001:
                painter.setOpacity(_clamp01(channels.foreground_alpha))
                origin = QPointF(
                    plan.lyrics_fg_origin.x() + channels.horizontal,
                    plan.lyrics_fg_origin.y() + channels.foreground_offset,
                )
                _draw_lyrics_layer(painter, origin, plan.lyrics_fg, channels)
                painter.setOpacity(1.0)
        else:
            if plan.lyrics_bg is not None and channels.background_alpha > 0.001:
                painter.setOpacity(_clamp01(channels.background_alpha))
                painter.drawPixmap(plan.lyrics_bg_origin, plan.lyrics_bg)
                painter.setOpacity(1.0)
            if plan.lyrics_fg is not None and channels.foreground_alpha > 0.001:
                painter.setOpacity(_clamp01(channels.foreground_alpha))
                origin = QPointF(
                    plan.lyrics_fg_origin.x() + channels.horizontal,
                    plan.lyrics_fg_origin.y() + channels.foreground_offset,
                )
                _draw_lyrics_layer(painter, origin, plan.lyrics_fg, channels)
                painter.setOpacity(1.0)
            if plan.cover is not None and plan.cover_to is not None:
                rect = lerp_rect(plan.cover_from, plan.cover_to, channels.cover)
                center = rect.center()
                rect.setWidth(rect.width() * channels.cover_scale * channels.compression)
                rect.setHeight(rect.height() * channels.cover_scale)
                rect.moveCenter(center)
                radius = plan.cover_from_radius + (
                    plan.cover_to_radius - plan.cover_from_radius
                ) * channels.cover
                _draw_cover(
                    painter,
                    plan.cover,
                    rect,
                    radius,
                    1.0,
                    channels.cover,
                    channels.sheen,
                    channels.shade,
                )
        painter.restore()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        del event
        plan = self._plan
        if plan is None:
            return
        if self._active:
            self._advance_phase()
        painter = QPainter(self)
        self._draw(painter, plan, motion_channels(plan.mode, self._u, plan.style))
        painter.end()
        if self._active:
            now = self._now()
            if self._last_paint_time is not None:
                self._paint_intervals.append((now - self._last_paint_time) * 1000.0)
            self._last_paint_time = now
            self._paint_times.append(now)

    # ------------------------------------------------------------- evidence

    def debug_state(self) -> dict:
        plan = self._plan or self._last_plan
        if plan is None:
            return {"active": False, "overlay_visible": self.isVisible()}
        phase = self.progress()
        channels = motion_channels(plan.mode, phase, plan.style)
        if plan.cover is not None and plan.cover_to is not None:
            cover_rect = lerp_rect(plan.cover_from, plan.cover_to, channels.cover)
            center = cover_rect.center()
            cover_rect.setWidth(cover_rect.width() * channels.cover_scale * channels.compression)
            cover_rect.setHeight(cover_rect.height() * channels.cover_scale)
            cover_rect.moveCenter(center)
            cover_radius = plan.cover_from_radius + (
                plan.cover_to_radius - plan.cover_from_radius
            ) * channels.cover
        elif plan.cover is not None:
            cover_rect = QRectF(plan.cover_from)
            center = cover_rect.center()
            cover_rect.setWidth(cover_rect.width() * channels.cover_scale * channels.compression)
            cover_rect.setHeight(cover_rect.height() * channels.cover_scale)
            cover_rect.moveCenter(center)
            cover_radius = plan.cover_from_radius * channels.cover_scale
        else:
            cover_rect = None
            cover_radius = 0.0
        return {
            "active": self._active,
            "overlay_visible": self.isVisible(),
            "mode": plan.mode,
            "style": plan.style,
            "target": self._target,
            "phase": phase,
            "duration_ms": self._duration_ms,
            "overlay_geometry": self.geometry().getRect(),
            "region": plan.region.getRect(),
            "cover_rect": None
            if cover_rect is None
            else [cover_rect.x(), cover_rect.y(), cover_rect.width(), cover_rect.height()],
            "cover_radius": cover_radius,
            "cover_from": [
                plan.cover_from.x(),
                plan.cover_from.y(),
                plan.cover_from.width(),
                plan.cover_from.height(),
            ]
            if plan.cover is not None
            else None,
            "cover_to": None
            if plan.cover_to is None
            else [
                plan.cover_to.x(),
                plan.cover_to.y(),
                plan.cover_to.width(),
                plan.cover_to.height(),
            ],
            "channels": {
                "cover": channels.cover,
                "album_alpha": channels.album_alpha,
                "background_alpha": channels.background_alpha,
                "foreground_alpha": channels.foreground_alpha,
                "foreground_offset": channels.foreground_offset,
                "cover_scale": channels.cover_scale,
                "sheen": channels.sheen,
            },
            "finish_count": self._finish_count,
            "cancel_count": self._cancel_count,
        }

    def reset_perf(self) -> None:
        self._paint_times = []
        self._paint_intervals = []
        self._last_paint_time = None

    @staticmethod
    def _percentile(sorted_values: list[float], fraction: float) -> float:
        if not sorted_values:
            return 0.0
        index = min(len(sorted_values) - 1, max(0, math.ceil(len(sorted_values) * fraction) - 1))
        return sorted_values[index]

    def perf_summary(self) -> dict:
        intervals = list(self._paint_intervals)
        ordered = sorted(intervals)
        return {
            "paint_events": len(self._paint_times),
            "interval_samples": len(intervals),
            "median_ms": self._percentile(ordered, 0.5),
            "p95_ms": self._percentile(ordered, 0.95),
            "max_ms": max(ordered) if ordered else 0.0,
            "over_33_4_ms": sum(1 for value in intervals if value > 33.4),
            "intervals_ms": intervals,
        }


__all__ = [
    "AlbumCapture",
    "BACKGROUND_FADE_MS",
    "COMPACT_MS",
    "COMPACT_RISE_PX",
    "COMPACT_SHRINK",
    "CoverMotionOverlay",
    "CoverMotionPlan",
    "IMMERSIVE_ENTER_MS",
    "IMMERSIVE_EXIT_MS",
    "LYRICS_DELAY_MS",
    "LYRICS_RISE_MS",
    "LYRICS_RISE_PX",
    "LyricsCapture",
    "MotionChannels",
    "OLD_CONTENT_FADE_MS",
    "SHEEN_BAND_FRACTION",
    "SHEEN_PEAK_ALPHA",
    "STANDARD_ENTER_MS",
    "STANDARD_EXIT_MS",
    "capture_cover_motion_endpoint",
    "ease_out_cubic",
    "full_duration_ms",
    "make_cover_motion_plan",
    "motion_channels",
    "refresh_live_lyrics_snapshot",
    "render_widget_layer",
]
