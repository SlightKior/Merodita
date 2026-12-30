"""主舞台的歌词显示：逐行滚动、静态歌词和无歌词荒原。"""

from __future__ import annotations

from collections import OrderedDict
import bisect
import math
import time

from PySide6.QtCore import QEvent, QPropertyAnimation, QPointF, QRect, QRectF, QSize, Qt, QTimer, QEasingCurve, QVariantAnimation, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
    QStaticText,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QListWidget,
    QHBoxLayout,
    QSlider,
    QPushButton,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..lyrics import (
    KAOMOJI,
    KAOMOJI_DWELL_DEFAULT_MS,
    KAOMOJI_DWELL_MAX_MS,
    KAOMOJI_DWELL_MIN_MS,
    EMPTY_LYRICS_MESSAGE,
    LyricsDocument,
    ResolvedLyrics,
)
from ..timeline import format_timecode
from .listening import ListeningIcon, ListeningProgress
from .micro_motion import PaintFade
from .theme import COLORS
from .widgets import (
    ElidedLabel,
    FavoriteHeartButton,
    NetEasePlayButton,
    NetEaseTransportButton,
    ReturnArrowButton,
    ui_font,
)


LYRIC_ANIMATION_SECONDS = 0.48
LYRIC_BROWSE_RETURN_SECONDS = 5.0


def _ease_out_cubic(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return 1.0 - (1.0 - value) ** 3


def _ease_in_out(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


class LyricsView(QWidget):
    """Shared lyric stage for the player and listening layouts."""

    artwork_clicked = Signal()

    back_requested = Signal()
    seek_requested = Signal(int)
    scrolling_changed = Signal(bool)

    def __init__(
        self, parent: QWidget | None = None, *, presentation: str = "standard"
    ) -> None:
        super().__init__(parent)
        self.background_fade = PaintFade(self, 500)
        self.artwork_fade = PaintFade(self, 320)
        self._scaled_cover_cache = {}
        self._art_layer = None
        self._presentation = (
            presentation if presentation in {"compact", "standard", "immersive", "listening"} else "standard"
        )
        self.setObjectName("LyricsView")
        self.setProperty("presentation", self._presentation)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(
            "沉浸歌词，滚轮或点击歌词调整进度，按 Esc 返回主界面"
            if self._presentation == "immersive"
            else "歌词，滚轮或点击歌词调整进度，左上角箭头返回主界面"
        )
        self._duration_ms = 0
        self._hit_lines: list[tuple[int, QRectF]] = []
        self._wheel_remainder = 0.0
        self._browse_index: int | None = None
        self._browse_changed_at = 0.0
        self._content_alpha = 1.0
        self._content_alpha_started = 0.0
        self._track_id: int | None = None
        self._signature: tuple | None = None
        self._title = ""
        self._artist = ""
        self._source_label = ""
        self._document = LyricsDocument()
        self._lines = ()
        self._times: list[int] = []
        self._timed = False
        self._position_ms = 0
        self._current_index = -1
        self._visual_index = -0.8
        self.motion_style = "soft"
        self.motion_enabled = True
        self.font_scale = 1.0
        self.line_spacing = 1.0
        self.translation = 0.64
        self.neighbor_alpha = 1.0
        self.anchor = 0.5
        self.pace = 1.0
        self.lyric_font = ''
        self.active_weight = 590
        self._line_cache = OrderedDict()
        self._plain_layout_cache = None
        self.shared_background = False
        self.alignment = "auto"
        self.reflection = True
        self._velocity = self._start_velocity = 0.0
        self._duration = LYRIC_ANIMATION_SECONDS
        self._phase = 1.0
        self._visual_from = 0.0
        self._visual_to = 0.0
        self._visual_started = 0.0
        self._animating = False
        self._scrolling = False
        self._dwell_ms = KAOMOJI_DWELL_DEFAULT_MS
        self._kaomoji_index = 0
        self._kaomoji_phase_started = time.monotonic()
        self._kaomoji_transition_started: float | None = None
        self._kaomoji_from = 0
        self._kaomoji_to = 0
        self._plain_scroll = 0.0
        self._plain_max_scroll = 0.0
        self._plain_motion = QVariantAnimation(self)
        self._plain_motion.setDuration(140)
        self._plain_motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._plain_motion.valueChanged.connect(self._set_plain_scroll)
        self._plain_motion.stateChanged.connect(self._sync_scrolling)
        self._browse_timer = QTimer(self)
        self._browse_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._browse_timer.setSingleShot(True)
        self._browse_timer.setInterval(round(LYRIC_BROWSE_RETURN_SECONDS * 1000))
        self._browse_timer.timeout.connect(self._on_animation_tick)
        self.browse_button = QPushButton(self)
        self.browse_button.setObjectName("GhostButton")
        self.browse_button.setToolTip("跳转到选中的歌词时间")
        self.browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_button.clicked.connect(self._activate_browse_line)
        self._browse_seek = QShortcut(self)
        self._browse_seek.setKeys([QKeySequence(Qt.Key.Key_Return), QKeySequence(Qt.Key.Key_Enter)])
        self._browse_seek.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._browse_seek.activated.connect(self._activate_browse_line)
        self._browse_seek.setEnabled(False)
        self.browse_button.hide()
        self._cover_path = ""
        self._cover: QPixmap | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_animation_tick)
        self.return_button = ReturnArrowButton(self)
        self.return_button.setToolTip("返回主界面")
        self.return_button.clicked.connect(self.back_requested.emit)
        if self._presentation == "listening":
            self.return_button.hide()
            self.setAccessibleName("聆听，点击封面打开音乐库，点击歌词跳转，按 Esc 返回专业布局")
        self._position_return_button()

    def sizeHint(self) -> QSize:
        if self._presentation == "compact":
            return QSize(190, 300)
        return QSize(680, 300)

    def minimumSizeHint(self) -> QSize:
        if self._presentation == "compact":
            return QSize(130, 190)
        return QSize(320, 190)

    def apply_appearance(self, options):
        self.shared_background = True
        self.lyric_font = options.font
        self.active_weight = options.weight
        self.motion_style = options.motion
        self.line_spacing = options.spacing / 100
        self.translation = options.translation / 100
        self.neighbor_alpha = options.dim / 100
        self.anchor = options.anchor / 100
        self.pace = options.pace / 100
        self._line_cache.clear()
        self._plain_layout_cache = None
        self.font_scale = options.size / 100
        self.alignment = options.align
        self.reflection = options.reflection
        self.update()

    def _position_return_button(self) -> None:
        size = 34 if self._presentation == "compact" else 46
        margin = 12.0 if self._presentation == "compact" else (34.0 if self._presentation == "immersive" else 24.0)
        top = 8.0 if self._presentation == "compact" else (20.0 if self._presentation == "immersive" else 14.0)
        if self.return_button.width() != size or not self.return_button.styleSheet():
            self.return_button.setStyleSheet(f"min-height:{size}px;max-height:{size}px;padding:0;border:none;")
        self.return_button.setFixedSize(size, size)
        self.return_button.move(round(margin), int(round(top)))
        self.return_button.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._position_return_button()
        if self._browse_index is not None:
            self._place_browse_button()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.DevicePixelRatioChange):
            self._line_cache.clear()
            self._plain_layout_cache = None
        super().changeEvent(event)

    def set_kaomoji_dwell(self, dwell_ms: int) -> None:
        self._dwell_ms = max(
            KAOMOJI_DWELL_MIN_MS, min(KAOMOJI_DWELL_MAX_MS, int(dwell_ms))
        )
        self._sync_timer()
        self.update()

    def set_content(
        self,
        resolved: ResolvedLyrics | None,
        *,
        track_id: int | None,
        title: str = "",
        artist: str = "",
        cover_path: str | None = None,
        dwell_ms: int | None = None,
        duration_ms: int | None = None,
    ) -> None:
        resolved = resolved or ResolvedLyrics()
        if dwell_ms is not None:
            self._dwell_ms = max(
                KAOMOJI_DWELL_MIN_MS, min(KAOMOJI_DWELL_MAX_MS, int(dwell_ms))
            )
        if duration_ms is not None:
            self._duration_ms = max(0, int(duration_ms))
        self._title = title or ""
        self._artist = artist or ""
        self._source_label = resolved.source_label if resolved.has_content else ""
        self._track_id = track_id
        cover_path = cover_path or ""
        if cover_path != self._cover_path:
            self._scaled_cover_cache.clear()
            self._cover_path = cover_path
            self._cover = QPixmap(cover_path) if cover_path else None
            if self._cover is not None and self._cover.isNull():
                self._cover = None
        signature = (track_id, resolved.raw, int(resolved.offset_ms))
        if signature != self._signature:
            self._signature = signature
            self._line_cache.clear()
            self._plain_layout_cache = None
            self._document = resolved.document
            self._lines = resolved.document.lines
            self._timed = resolved.document.timed and bool(self._lines)
            if self._timed:
                base_offset = int(resolved.document.offset_ms) + int(resolved.offset_ms)
                self._times = [
                    int(line.time_ms or 0) + base_offset for line in self._lines
                ]
            else:
                self._times = []
            self._current_index = -1
            self._animating = False
            self._visual_index = -0.8
            self._browse_index = None
            self._browse_timer.stop()
            self.browse_button.hide()
            self._browse_seek.setEnabled(False)
            self._plain_motion.stop()
            self._browse_changed_at = 0.0
            self._wheel_remainder = 0.0
            self._hit_lines.clear()
            self._content_alpha = 0.0 if self.isVisible() else 1.0
            self._content_alpha_started = time.monotonic()
            self._plain_scroll = 0.0
            if not self._lines:
                self._kaomoji_index = 0
                self._kaomoji_from = 0
                self._kaomoji_to = 0
                self._kaomoji_phase_started = time.monotonic()
                self._kaomoji_transition_started = None
            self._apply_position(animate=False)
        self._sync_timer()
        self.update()

    def set_position(self, position_ms: int) -> None:
        position = max(0, int(position_ms))
        if position == self._position_ms:
            return
        self._position_ms = position
        if self._timed:
            self._apply_position(animate=True)

    def _apply_position(self, *, animate: bool) -> None:
        if not self._timed or not self._times:
            return
        index = bisect.bisect_right(self._times, self._position_ms) - 1
        if index == self._current_index:
            return
        self._current_index = index
        if self._browse_index is None:
            self._animate_visual(animate=animate)

    def _display_index(self) -> int:
        if self._browse_index is not None:
            return self._browse_index
        return self._current_index

    def _animate_visual(self, *, animate: bool, continuous: bool = False) -> None:
        index = self._display_index()
        target = float(index) if index >= 0 else -0.8
        now = time.monotonic()
        if self._animating and animate and self.motion_enabled:
            phase = min(1.0, max(0.0, (now - self._visual_started) / self._duration))
            self._visual_index, self._velocity = self._sample_motion(phase)
        if animate and self.motion_enabled and self.isVisible() and abs(target - self._visual_index) > 0.0001:
            delta = target - self._visual_index
            duration = LYRIC_ANIMATION_SECONDS
            if self._browse_index is not None:
                duration = min(0.55, 0.18 + 0.055 * max(0.0, abs(delta) - 1.0))
            self._duration = duration / self.pace
            if self._browse_index is None and 0 <= index < len(self._times) - 1:
                interval = (self._times[index + 1] - self._times[index]) / 1000
                self._duration = min(self._duration, max(0.12, interval * 0.8))
            # Bound travel on seeks, retain forward velocity on rapid lines.
            if abs(delta) > 4 and not continuous:
                self._visual_index = target - math.copysign(1.4, delta)
                self._velocity = 0.0
            self._phase = 0.0
            self._start_velocity = self._velocity if self._animating else 0.0
            self._visual_from = self._visual_index
            self._visual_to = target
            self._visual_started = now
            self._animating = True
        else:
            self._visual_index = target
            self._animating = False
        self._sync_timer()
        self.update(self._content_geometry()[1].toAlignedRect())

    def _sample_motion(self, phase):
        # Monotone cubic Hermite, ending at rest.
        distance = self._visual_to - self._visual_from
        tangent = min(2.6, max(0.0, self._start_velocity * self._duration / distance))
        rest = 1 - phase
        offset = phase * phase * (3 - 2 * phase) + tangent * phase * rest * rest
        slope = 6 * phase * rest + tangent * rest * (1 - 3 * phase)
        return self._visual_from + distance * offset, distance * slope / self._duration

    def _browse_step(self, steps: int) -> bool:
        if not self._timed or not self._lines:
            return False
        base = self._browse_index if self._browse_index is not None else max(0, self._current_index)
        target = max(0, min(len(self._lines) - 1, base + int(steps)))
        unchanged = self._browse_index == target
        self._browse_index = target
        self._browse_changed_at = time.monotonic()
        self._browse_timer.start()
        if not unchanged:
            timestamp = format_timecode(max(0, min(self._duration_ms, self._times[target])), compact=True)
            self.browse_button.setText(f"▶  {timestamp}")
            self.browse_button.setAccessibleName(f"跳转到选中歌词 {timestamp}")
            self._place_browse_button()
            self.browse_button.show()
            self._browse_seek.setEnabled(True)
            self._animate_visual(animate=True, continuous=True)
        return True

    def _place_browse_button(self) -> None:
        rect = self._content_geometry()[1]
        wide = rect.width() >= 350.0
        width = self._browse_rail_width() - 8
        height = max(28, self.browse_button.sizeHint().height())
        y = rect.top() + rect.height() * self.anchor - height / 2 if wide else rect.bottom() - height - 3
        self.browse_button.setGeometry(round(rect.right() - width - 4), round(y), width, height)
        self.browse_button.raise_()

    def _browse_rail_width(self) -> int:
        return max(86, QFontMetrics(self.browse_button.font()).horizontalAdvance("▶  0:00:00") + 32)

    def _activate_browse_line(self) -> None:
        if self._browse_index is not None:
            self._activate_line(self._browse_index)

    @property
    def scrolling(self) -> bool:
        return self._scrolling

    def _sync_scrolling(self) -> None:
        scrolling = self.isVisible() and (
            self._animating or self._plain_motion.state() == QVariantAnimation.State.Running
        )
        if scrolling != self._scrolling:
            self._scrolling = scrolling
            self.scrolling_changed.emit(scrolling)

    def _sync_timer(self) -> None:
        self._sync_scrolling()
        if not self.isVisible():
            self._timer.stop()
            return
        timed_motion = self._content_alpha < 1.0 or (
            self._timed and self._animating
        )
        needs_tick = timed_motion or not self._lines
        interval = (
            16
            if timed_motion
            or (not self._lines and self._kaomoji_transition_started is not None)
            else 50
        )
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        if needs_tick and not self._timer.isActive():
            self._timer.start()
        elif not needs_tick and self._timer.isActive():
            self._timer.stop()

    def _on_animation_tick(self) -> None:
        now = time.monotonic()
        changed = False
        if self._content_alpha < 1.0:
            progress = min(1.0, max(0.0, (now - self._content_alpha_started) / 0.36))
            self._content_alpha = _ease_out_cubic(progress)
            changed = True
        if (
            self._timed
            and self._browse_index is not None
            and (not self._browse_timer.isActive() or now - self._browse_changed_at >= LYRIC_BROWSE_RETURN_SECONDS)
        ):
            self._browse_index = None
            self._browse_timer.stop()
            self.browse_button.hide()
            self._browse_seek.setEnabled(False)
            self._animate_visual(animate=True)
            changed = True
        if self._timed and self._animating:
            progress = (now - self._visual_started) / self._duration
            self._phase = min(1.0, progress)
            self._visual_index, self._velocity = self._sample_motion(self._phase)
            changed = True
            if progress >= 1.0:
                self._visual_index = self._visual_to
                self._animating = False
        elif not self._lines and self._content_alpha >= 1.0:
            if self._kaomoji_transition_started is not None:
                changed = True
                if now - self._kaomoji_transition_started >= 0.42:
                    self._kaomoji_index = self._kaomoji_to
                    self._kaomoji_phase_started = now
                    self._kaomoji_transition_started = None
            elif now - self._kaomoji_phase_started >= self._dwell_ms / 1000.0:
                self._kaomoji_from = self._kaomoji_index
                self._kaomoji_to = (self._kaomoji_index + 1) % len(KAOMOJI)
                self._kaomoji_transition_started = now
                changed = True
        if changed:
            self.update(self._content_geometry()[1].toAlignedRect())
        self._sync_timer()

    def _advance_kaomoji(self, step: int) -> None:
        if self._lines:
            return
        self._kaomoji_index = (self._kaomoji_index + step) % len(KAOMOJI)
        self._kaomoji_from = self._kaomoji_index
        self._kaomoji_to = self._kaomoji_index
        self._kaomoji_transition_started = None
        self._kaomoji_phase_started = time.monotonic()
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        self.background_fade.clear()
        self.artwork_fade.clear()
        self._art_layer = None
        self.stop_animation()
        self.browse_button.hide()
        self._browse_seek.setEnabled(False)
        if self._browse_index is not None:
            self._browse_index = None
            self._visual_index = float(self._current_index) if self._current_index >= 0 else -0.8
            self._animating = False
        super().hideEvent(event)

    def stop_animation(self) -> None:
        if self._animating:
            self._visual_index = self._visual_to
            self._animating = False
        self._timer.stop()
        self._browse_timer.stop()
        self._plain_motion.stop()
        self._sync_scrolling()

    def _paint_background(self, painter: QPainter) -> None:
        self._paint_background_base(painter)
        self.background_fade.draw(painter)

    def _scaled_cover(self, layer, size):
        ratio = self.devicePixelRatioF()
        key = (size, ratio)
        cached = self._scaled_cover_cache.get(layer)
        if cached is not None and cached[0] == key:
            return cached[1]
        pixmap = self._cover.scaled(
            size * ratio, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        pixmap.setDevicePixelRatio(ratio)
        self._scaled_cover_cache[layer] = (key, pixmap)
        return pixmap

    def _paint_background_base(self, painter: QPainter) -> None:
        """Compact lyrics are frameless; standard/immersive use full-bleed art."""

        if self._presentation == "compact":
            return
        if self.shared_background:
            return
        rect = QRectF(self.rect())
        painter.save()
        painter.setClipRect(rect)
        base = QColor(COLORS["topbar"])
        painter.fillRect(rect, base)
        if self._cover is not None:
            scaled = self._scaled_cover("background", rect.size().toSize())
            logical = scaled.deviceIndependentSize()
            painter.setOpacity(0.62 if self._presentation == "immersive" else 0.48)
            painter.drawPixmap(
                round(rect.center().x() - logical.width() / 2.0),
                round(rect.center().y() - logical.height() / 2.0),
                scaled,
            )
            painter.setOpacity(1.0)
        # The reference keeps artwork vivid on the left and gives the lyric
        # column a calmer scrim. The theme colour keeps light and dark themes
        # readable without a rectangular card or border.
        scrim = QLinearGradient(rect.left(), 0.0, rect.right(), 0.0)
        start = QColor(COLORS["topbar"])
        start.setAlpha(105)
        middle = QColor(COLORS["panel"])
        middle.setAlpha(150)
        end = QColor(COLORS["topbar"])
        end.setAlpha(225)
        scrim.setColorAt(0.0, start)
        scrim.setColorAt(0.42, middle)
        scrim.setColorAt(1.0, end)
        painter.fillRect(rect, QBrush(scrim))
        painter.restore()

    def _content_geometry(self) -> tuple[QRectF | None, QRectF]:
        width, height = float(self.width()), float(self.height())
        if self._presentation == "compact":
            return None, QRectF(7.0, 40.0, max(40.0, width - 14.0), max(40.0, height - 48.0))
        if self._presentation == "listening":
            side = min(width * 0.33, height * 0.68)
            center_x = width * 0.245
            artwork = QRectF(center_x - side / 2, (height - side - 80) / 2, side, side)
            lyrics = QRectF(width * 0.49, 16, width * 0.46, height - 32)
            return artwork, lyrics
        immersive = self._presentation == "immersive"
        margin_x = max(28.0, width * (0.055 if immersive else 0.045))
        top = 88.0 if immersive else 70.0
        bottom = 26.0 if immersive else 20.0
        available_h = max(100.0, height - top - bottom)
        art_size = min(available_h * 0.76, width * (0.34 if immersive else 0.32))
        if width < 620.0:
            art_size = min(available_h * 0.56, width * 0.27)
        art_rect = QRectF(
            margin_x,
            top + (available_h - art_size) / 2.0,
            art_size,
            art_size,
        )
        gap = max(22.0, width * (0.042 if immersive else 0.036))
        lyrics_left = art_rect.right() + gap
        lyrics_rect = QRectF(
            lyrics_left,
            top,
            max(120.0, width - lyrics_left - margin_x),
            available_h,
        )
        return art_rect, lyrics_rect

    def capture_track_fades(self):
        rect, _ = self._content_geometry()
        self.background_fade.capture(self._paint_background_base)
        if rect is not None:
            self.artwork_fade.capture(lambda painter: self._paint_artwork_base(painter, rect))
        return self.background_fade, self.artwork_fade

    def _paint_artwork(self, painter: QPainter, rect: QRectF) -> None:
        if self._cover is None:
            self._art_layer = None
        else:
            ratio = self.devicePixelRatioF()
            key = (self._cover.cacheKey(), rect.size(), ratio, self.reflection)
            if self._art_layer is None or self._art_layer[0] != key:
                bounds = rect.adjusted(-25, -25, 25, 35 + rect.height() * 0.16)
                layer = QPixmap(bounds.size().toSize() * ratio)
                layer.setDevicePixelRatio(ratio)
                layer.fill(Qt.transparent)
                brush = QPainter(layer)
                brush.setRenderHint(QPainter.Antialiasing)
                self._paint_artwork_base(brush, QRectF(QPointF(25, 25), rect.size()))
                brush.end()
                self._art_layer = (key, layer)
            painter.drawPixmap(rect.topLeft() - QPointF(25, 25), self._art_layer[1])
        self.artwork_fade.draw(painter)

    def _paint_artwork_base(self, painter: QPainter, rect: QRectF) -> None:
        if self._cover is None:
            return
        painter.save()
        painter.setPen(Qt.NoPen)
        for spread in range(2, 24, 2):
            painter.setBrush(QColor(8, 12, 32, 5))
            painter.drawRoundedRect(rect.adjusted(-spread, 9-spread, spread, 9+spread), 18+spread, 18+spread)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 12.0, 12.0)
        painter.setClipPath(clip)
        scaled = self._scaled_cover("artwork", rect.size().toSize())
        logical = scaled.deviceIndependentSize()
        painter.drawPixmap(
            round(rect.center().x() - logical.width() / 2.0),
            round(rect.center().y() - logical.height() / 2.0),
            scaled,
        )
        painter.restore()
        if self.reflection and self._presentation in ("immersive", "listening"):
            painter.save()
            height = min(32.0, rect.height() * 0.16) if self._presentation == "listening" else rect.height() * 0.16
            painter.translate(rect.left(), rect.bottom() + 4)
            painter.scale(1, -1)
            painter.setClipPath(clip.translated(-rect.left(), -rect.bottom()))
            target = QRectF(0, -rect.height(), rect.width(), rect.height())
            for band in range(24):
                painter.save()
                painter.setOpacity(0.19 * (1 - band / 24) ** 2)
                painter.setClipRect(QRectF(0, -height * (band + 1) / 24,
                                           rect.width(), height / 24), Qt.IntersectClip)
                painter.drawPixmap(target, scaled, QRectF(scaled.rect()))
                painter.restore()
            painter.restore()

    def transition_artwork_rect(self) -> QRectF | None:
        """Target artwork rect for the shared-cover transition (view coords)."""

        if self._cover is None:
            return None
        art, _content = self._content_geometry()
        return QRectF(art) if art is not None else None

    def transition_artwork_radius(self) -> float:
        return 12.0

    def transition_revision(self) -> tuple:
        """Cheap state fingerprint used to refresh transition snapshots only on change."""

        return (
            self._signature,
            self._current_index,
            round(float(self._visual_index), 4),
            self._browse_index,
            round(float(self._content_alpha), 4),
            self._kaomoji_index,
            self._kaomoji_from,
            self._kaomoji_to,
            self._kaomoji_transition_started is not None,
            self._plain_scroll,
        )

    def paint_transition_background(self, painter: QPainter) -> None:
        """Paint only the full-bleed background layer used by a motion snapshot."""

        self._paint_background_base(painter)

    def paint_transition_foreground(self, painter: QPainter) -> None:
        """Paint lyrics/header without background or the shared artwork."""

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        outer = QRectF(self.rect())
        self._paint_header(painter, outer)
        _art_rect, content = self._content_geometry()
        painter.setOpacity(1.0)
        if not self._lines:
            self._paint_empty(painter, content)
        elif self._timed:
            self._paint_timed(painter, content)
        else:
            self._paint_plain(painter, content)
        painter.restore()

    def _paint_album_info(self, painter: QPainter, artwork: QRectF) -> None:
        painter.save()
        if self._cover is None:
            painter.setPen(Qt.NoPen)
            tint = QColor(COLORS["text"])
            tint.setAlpha(23)
            painter.setBrush(tint)
            painter.drawRoundedRect(artwork, 16, 16)
            radius = artwork.width() * 0.36
            painter.drawEllipse(artwork.center(), radius, radius)
            painter.setBrush(QColor(COLORS["accent"]))
            painter.drawEllipse(artwork.center(), radius * 0.32, radius * 0.32)
            painter.setBrush(QColor(COLORS["panel"]))
            painter.drawEllipse(artwork.center(), radius * 0.05, radius * 0.05)
        y = artwork.bottom() + 22
        for value, size, role in ((self._title or "选择歌曲", 17, "text_strong"),
                                  (self._artist, 11, "text_muted")):
            painter.setFont(ui_font(size, bold=role == "text_strong"))
            painter.setPen(QColor(COLORS[role]))
            metrics = painter.fontMetrics()
            label = metrics.elidedText(value, Qt.ElideRight, int(artwork.width()))
            box = QRectF(artwork.left(), y, artwork.width(), metrics.height() + 2)
            painter.drawText(box, Qt.AlignCenter, label)
            y = box.bottom() + 5
        painter.restore()

    def _paint_header(self, painter: QPainter, rect: QRectF) -> None:
        compact = self._presentation == "compact"
        title = (self._source_label or "歌词") if compact else self._title
        if compact and title:
            tag = QColor(COLORS["text"])
            tag.setAlpha(16)
            painter.setPen(Qt.NoPen)
            painter.setBrush(tag)
            painter.drawRoundedRect(QRectF(56, 12, max(1, rect.width() - 72), 26), 13, 13)
        limit = max(1, int(rect.width()) - (72 if compact else 174))
        left = 56 if compact else (rect.width() - limit) / 2
        for row, value in enumerate((title, "" if compact else self._artist)):
            if not value:
                continue
            font = ui_font(9 if compact or row else 12, bold=not row and not compact)
            painter.setFont(font)
            painter.setPen(QColor(COLORS["text_muted" if row or compact else "text_strong"]))
            label = QFontMetrics(font).elidedText(value, Qt.TextElideMode.ElideRight, limit)
            painter.drawText(QRectF(left, 12 + row * 24, limit, 26), Qt.AlignCenter, label)

    def _kaomoji_font(self, point_size: float) -> QFont:
        font = ui_font(point_size)
        families = [font.family()]
        for candidate in (
            "Segoe UI Symbol",
            "Microsoft Himalaya",
            "Yu Gothic UI",
            "Malgun Gothic",
            "Segoe UI Emoji",
        ):
            if candidate not in families:
                families.append(candidate)
        font.setFamilies(families)
        return font

    def _fit_kaomoji_font(self, text: str, point_size: float, max_width: float) -> QFont:
        size = float(point_size)
        while size > 8.0:
            font = self._kaomoji_font(size)
            if QFontMetrics(font).horizontalAdvance(text) <= max_width:
                return font
            size -= 0.5
        return self._kaomoji_font(8.0)

    def _paint_empty(self, painter: QPainter, rect: QRectF) -> None:
        center = rect.center()
        mode = self._presentation
        phrase = EMPTY_LYRICS_MESSAGE
        if mode == "compact":
            phrase_pt, phrase_h, phrase_offset = 11.6, 70.0, -32.0
            emoji_pt, emoji_offset, area_pad, rise = 18.0, 38.0, 8.0, 24.0
        elif mode == "immersive":
            phrase_pt, phrase_h, phrase_offset = 27.0, 74.0, -78.0
            emoji_pt, emoji_offset, area_pad, rise = 38.0, 58.0, 80.0, 52.0
        else:
            phrase_pt, phrase_h, phrase_offset = 19.0, 54.0, -44.0
            emoji_pt, emoji_offset, area_pad, rise = 28.0, 42.0, 48.0, 38.0
        phrase_font = ui_font(phrase_pt, bold=True)
        painter.setFont(phrase_font)
        phrase_color = QColor(COLORS["text_strong"])
        painter.setPen(phrase_color)
        phrase_y = center.y() + phrase_offset
        pad = 10.0 if mode == "compact" else 30.0
        painter.drawText(
            QRectF(rect.left() + pad, phrase_y - phrase_h / 2.0, rect.width() - 2.0 * pad, phrase_h),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            phrase,
        )
        emoji_y = center.y() + emoji_offset
        emoji_half = 32.0 if mode == "compact" else 46.0
        emoji_area = QRectF(
            rect.left() + area_pad,
            emoji_y - emoji_half,
            max(40.0, rect.width() - 2.0 * area_pad),
            emoji_half * 2.0,
        )
        painter.save()
        painter.setClipRect(emoji_area)
        if self._kaomoji_transition_started is None:
            entries = ((self._kaomoji_index, emoji_y, 1.0),)
        else:
            progress = _ease_in_out(
                (time.monotonic() - self._kaomoji_transition_started) / 0.42
            )
            entries = (
                (self._kaomoji_from, emoji_y - progress * rise, 1.0 - progress),
                (self._kaomoji_to, emoji_y + (1.0 - progress) * rise, progress),
            )
        for index, y, opacity in entries:
            if opacity <= 0.0:
                continue
            color = QColor(COLORS["text_strong"])
            color.setAlpha(max(0, min(255, round(255 * opacity))))
            painter.setPen(color)
            text = KAOMOJI[index]
            emoji_font = self._fit_kaomoji_font(text, emoji_pt, emoji_area.width())
            metrics = QFontMetrics(emoji_font)
            painter.setFont(emoji_font)
            width = metrics.horizontalAdvance(text)
            painter.drawText(
                QPointF(center.x() - width / 2.0, y + metrics.capHeight() / 2.0),
                text,
            )
        painter.restore()

    def _line_font(self, point_size: float, bold: bool) -> QFont:
        font = ui_font(point_size, bold=bold)
        if self.lyric_font:
            font.setFamily(self.lyric_font)
        return font

    def _static_text(self, value: str, width: int, font: QFont, *, plain: bool = False):
        align = {"left": Qt.AlignLeft, "right": Qt.AlignRight, "center": Qt.AlignHCenter}
        default = Qt.AlignHCenter if plain or self._presentation == "compact" else Qt.AlignLeft
        option = QTextOption(align.get(self.alignment, default))
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        text = QStaticText(value)
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setTextWidth(width)
        text.setTextOption(option)
        text.prepare(QTransform(), font)
        return text, max(text.size().height(), QFontMetrics(font).height())

    def _line_layout(self, value: str, width: int, active: bool) -> tuple:
        key = (value, width, active)
        cached = self._line_cache.get(key)
        if cached is not None:
            self._line_cache.move_to_end(key)
            return cached
        size = {"compact": 13, "standard": 18, "listening": 24, "immersive": 28}[self._presentation]
        size *= self.font_scale
        primary = self._line_font(size, False)
        primary.setWeight(QFont.Weight(self.active_weight if active else 400))
        secondary = self._line_font(max(8.8, size * self.translation), False)
        gap = {"compact": 3.0, "immersive": 6.0}.get(self._presentation, 5.0)
        parts = []
        top = 0.0
        for index, part in enumerate(value.split("\n")):
            font = secondary if index else primary
            text, height = self._static_text(part, width, font)
            parts.append((text, font, top))
            top += height + gap
        result = (top - gap, parts)
        if len(self._line_cache) >= 256:
            self._line_cache.popitem(last=False)
        self._line_cache[key] = result
        return result

    def _draw_lyric_line(self, painter, layout, left, center_y, weight, selected) -> None:
        total, parts = layout
        y = center_y - total / 2.0
        alpha = round(255 * weight * (1 + (self.neighbor_alpha - 1) * (1 - weight)))
        for index, (text, font, top) in enumerate(parts):
            if index:
                color = QColor(COLORS["text_muted"])
                color.setAlpha(max(0, min(255, round(alpha * 0.78))))
            else:
                role = "accent_hover" if selected else "text_strong" if weight > 0.6 else "text"
                color = QColor(COLORS[role])
                color.setAlpha(max(0, min(255, alpha)))
            painter.setPen(color)
            painter.setFont(font)
            painter.drawStaticText(QPointF(left, y + top), text)

    def _paint_timed(self, painter: QPainter, rect: QRectF) -> None:
        mode = self._presentation
        compact = mode == "compact"
        self._hit_lines = []
        if compact:
            width = max(48.0, rect.width() - 8.0)
        elif mode == "immersive":
            width = max(120.0, min(rect.width() - 36.0, 1120.0))
        else:
            width = min(rect.width() - 24.0, 920.0)
            if width < 120.0:
                width = max(80.0, rect.width() - 16.0)
        rail = self._browse_rail_width() if rect.width() >= 350 else 0
        width = max(40, int(width - rail))
        center_x = rect.center().x() - rail / 2
        left = center_x - width / 2
        visual = self._visual_index
        pivot = max(0, min(len(self._lines) - 1, math.floor(visual)))
        gap = (15 if compact else 32 if mode == "immersive" else 22) * self.line_spacing
        first, last = max(0, pivot - 6), min(len(self._lines), pivot + 8)
        layouts = {i: self._line_layout(self._lines[i].text, width, True)
                   for i in range(first, last)}
        heights = {i: layout[0] for i, layout in layouts.items()}
        positions = {first: 0.0}
        for i in range(first + 1, last):
            positions[i] = positions[i-1] + gap + (heights[i-1] + heights[i]) / 2

        def offset(value):
            base = min(last - 1, max(first, math.floor(value)))
            step = positions.get(base + 1, positions[base] + heights[base] + gap) - positions[base]
            return positions[base] + (value - base) * step

        painter.save()
        painter.setClipRect(rect)
        if self._browse_index is not None:
            marker = QColor(COLORS["accent"])
            marker.setAlpha(38)
            painter.setPen(Qt.NoPen)
            painter.setBrush(marker)
            center = rect.top() + rect.height() * self.anchor
            band = min(24.0, (heights.get(self._browse_index, 24.0) + 10) / 2)
            painter.drawRoundedRect(QRectF(rect.left(), center - band, rect.width(), band * 2), 8, 8)
            marker.setAlpha(200)
            painter.setBrush(marker)
            painter.drawRoundedRect(QRectF(rect.left(), center - 8, 3, 16), 1.5, 1.5)
        stagger = {"soft": 0.042, "lively": 0.084}.get(self.motion_style, 0.0)
        previous_bottom = -math.inf
        for index in range(first, last):
            line_height = heights[index]
            line_visual = visual
            if self._animating and stagger and self._duration >= 0.28:
                distance = min(3, abs(index - self._visual_to))
                # Skew the phase with zero displacement at both endpoints.
                phase = self._phase
                phase -= stagger * distance * 4 * phase * (1 - phase)
                line_visual, _ = self._sample_motion(max(0.0, phase))
            center_y = rect.top() + rect.height() * self.anchor + positions[index] - offset(line_visual)
            center_y = max(previous_bottom + line_height / 2 + gap * 0.4, center_y)
            previous_bottom = center_y + line_height / 2
            edge = rect.height() / 2 - abs(center_y - rect.center().y())
            if edge < -line_height / 2:
                continue
            fade = min(1.0, max(0.0, (edge + line_height / 2) / (rect.height() * 0.26)))
            distance = abs(index - visual)
            if mode == "listening":
                weight = fade * (0.23 + 0.77 * math.exp(-0.64 * distance ** 1.3))
            else:
                weight = fade * (0.12 + 0.88 * math.exp(-0.84 * distance ** 1.3))
            self._hit_lines.append(
                (
                    index,
                    QRectF(
                        center_x - width / 2.0,
                        center_y - line_height / 2.0 - 5.0,
                        width,
                        line_height + 10.0,
                    ),
                )
            )
            selected = index == self._browse_index
            if selected:
                weight = max(weight, fade * 0.93)
            layout = layouts[index] if selected or weight >= 0.72 else self._line_layout(
                self._lines[index].text, width, False,
            )
            self._draw_lyric_line(painter, layout, left, center_y, weight, selected)
        painter.restore()

    def _plain_font(self) -> QFont:
        size = {"compact": 9.2, "immersive": 14.0, "standard": 11.6, "listening": 14.0}
        return self._line_font(size[self._presentation] * self.font_scale, False)

    def _plain_layout(self, width: int):
        if self._plain_layout_cache is not None and self._plain_layout_cache[0] == width:
            return self._plain_layout_cache[1:]
        font = self._plain_font()
        metrics = QFontMetrics(font)
        gap = max(8.0, metrics.height() * 0.38) * self.line_spacing
        entries = []
        bottoms = []
        y = 0.0
        bounds = QRect(0, 0, width, 4000)
        flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter)
        for line in self._lines:
            height = max(metrics.boundingRect(bounds, flags, line.text).height(), metrics.height())
            entries.append((line.text, y, height))
            bottoms.append(y + height)
            y += height + gap
        total = max(0.0, y - gap)
        self._plain_layout_cache = (width, font, entries, bottoms, total)
        return font, entries, bottoms, total

    def _paint_plain(self, painter: QPainter, rect: QRectF) -> None:
        if self._presentation == "compact":
            width = max(40.0, rect.width() - 12.0)
        elif self._presentation == "immersive":
            width = max(120.0, min(rect.width() - 36.0, 1080.0))
        else:
            width = min(rect.width() - 24.0, 900.0)
            if width < 120.0:
                width = max(80.0, rect.width() - 16.0)
        width = max(1, int(width))
        font, entries, bottoms, total = self._plain_layout(width)
        viewport = rect.adjusted(0.0, 8.0, 0.0, -10.0)
        self._plain_max_scroll = max(0.0, total - viewport.height() + 8.0)
        self._plain_scroll = max(0.0, min(self._plain_max_scroll, self._plain_scroll))
        painter.setFont(font)
        color = QColor(COLORS["text"])
        color.setAlpha(225)
        painter.setPen(color)
        painter.save()
        painter.setClipRect(viewport)
        left = rect.center().x() - width / 2.0
        first = bisect.bisect_left(bottoms, self._plain_scroll - 8.0)
        for index in range(first, len(entries)):
            text, y, height = entries[index]
            draw_y = viewport.top() + y - self._plain_scroll
            if draw_y > viewport.bottom() + 8.0:
                break
            painter.drawText(
                QRectF(left, draw_y, width, height + 1.0),
                {"left": Qt.AlignLeft, "right": Qt.AlignRight}.get(self.alignment, Qt.AlignHCenter)
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap,
                text,
            )
        painter.restore()
        if self._plain_max_scroll > 0.0:
            track_x = rect.right() - 19.0
            track = QRectF(track_x, viewport.top() + 4.0, 4.0, viewport.height() - 8.0)
            painter.setPen(Qt.PenStyle.NoPen)
            track_color = QColor(COLORS["text_muted"])
            track_color.setAlpha(45)
            painter.setBrush(track_color)
            painter.drawRoundedRect(track, 2.0, 2.0)
            fraction = viewport.height() / max(1.0, viewport.height() + self._plain_max_scroll)
            handle_height = max(28.0, track.height() * fraction)
            travel = max(0.0, track.height() - handle_height)
            ratio = self._plain_scroll / self._plain_max_scroll if self._plain_max_scroll else 0.0
            handle = QRectF(track_x, track.top() + travel * ratio, 4.0, handle_height)
            handle_color = QColor(COLORS["accent"])
            handle_color.setAlpha(190)
            painter.setBrush(handle_color)
            painter.drawRoundedRect(handle, 2.0, 2.0)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self._paint_background(painter)
        if self._presentation != "listening" and event.rect().top() < 64:
            self._paint_header(painter, QRectF(self.rect()))
        art_rect, content = self._content_geometry()
        if art_rect is not None and event.rect().left() < art_rect.right() + 24:
            self._paint_artwork(painter, art_rect)
            if self._presentation == "listening":
                self._paint_album_info(painter, art_rect)
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, self._content_alpha)))
        if not self._lines:
            self._paint_empty(painter, content)
        elif self._timed:
            self._paint_timed(painter, content)
        else:
            self._paint_plain(painter, content)
        painter.restore()
        painter.end()

    def _request_seek(self, position_ms: int) -> None:
        if self._duration_ms <= 0:
            return
        target = max(0, min(self._duration_ms, int(round(position_ms))))
        self.seek_requested.emit(target)

    def _browse_from_wheel(self, delta: float) -> bool:
        if not delta or not self._timed or not self._lines:
            return False
        # Wheel down previews later lyric lines, wheel up earlier lines.
        # Playback is untouched until the user clicks the chosen line.
        self._wheel_remainder += -float(delta) / 120.0
        steps = int(self._wheel_remainder)
        if steps == 0:
            return True
        self._wheel_remainder -= steps
        return self._browse_step(steps)

    def _activate_line(self, index: int) -> None:
        self._browse_index = None
        self._browse_timer.stop()
        self.browse_button.hide()
        self._browse_seek.setEnabled(False)
        self._browse_changed_at = 0.0
        self._wheel_remainder = 0.0
        self._request_seek(int(self._times[index]))
        # A seek to the current position can leave the player position unchanged.
        # In that case settle the viewport and clear its selection overlay here.
        if self._visual_to != self._display_index() or not self._animating:
            self._animate_visual(animate=True)
        else:
            self.update(self._content_geometry()[1].toAlignedRect())

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._presentation == "listening" and not self._content_geometry()[1].contains(event.position()):
            event.ignore()
            return
        pixel = event.pixelDelta().y()
        delta = event.angleDelta().y()
        if self._timed and self._browse_from_wheel(pixel * (120.0 / 32.0) if pixel else delta):
            event.accept()
            return
        if self._lines and not self._timed and (pixel or delta) and self._plain_max_scroll:
            if pixel or not self.motion_enabled:
                self._plain_motion.stop()
                self._set_plain_scroll(self._plain_scroll - (pixel or delta / 120 * 52))
            else:
                distance = -delta / 120 * 52
                animation = self._plain_motion
                end = animation.endValue() if animation.state() == QVariantAnimation.State.Running else None
                if end is None or (end - self._plain_scroll) * distance < 0:
                    end = self._plain_scroll
                target = max(0.0, min(self._plain_max_scroll, end + distance))
                animation.stop()
                animation.setStartValue(self._plain_scroll)
                animation.setEndValue(target)
                animation.start()
            event.accept()
            return
        event.ignore()

    def _set_plain_scroll(self, position: float) -> None:
        self._plain_scroll = max(0.0, min(self._plain_max_scroll, position))
        self.update(self._content_geometry()[1].toAlignedRect())

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._presentation == "listening":
            artwork, lyrics = self._content_geometry()
            if event.button() == Qt.LeftButton and artwork.contains(event.position()):
                self.artwork_clicked.emit()
                event.accept()
                return
            if not lyrics.contains(event.position()):
                event.ignore()
                return
        if event.button() == Qt.MouseButton.LeftButton and self._timed and self._hit_lines:
            point = event.position()
            chosen: tuple[int, float] | None = None
            for index, rect in self._hit_lines:
                if rect.contains(point):
                    self._activate_line(index)
                    event.accept()
                    return
                distance = abs(point.y() - rect.center().y())
                if distance <= rect.height() / 2.0 + 24.0 and (chosen is None or distance < chosen[1]):
                    chosen = (index, distance)
            if chosen is not None:
                self._activate_line(chosen[0])
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if self._browse_step(1 if event.key() == Qt.Key.Key_Down else -1):
                event.accept()
                return
        if self._browse_index is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._activate_browse_line()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.back_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class LyricsNarrowTile(QWidget):
    """Compact lyric column that replaces only the album cover tile."""

    back_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("LyricsNarrowTile")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.overline = QLabel("歌词")
        self.overline.setObjectName("Overline")
        self.overline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.overline)
        self.view = LyricsView(presentation="compact")
        self.view.back_requested.connect(self.back_requested)
        layout.addWidget(self.view, 1)
        self.title = ElidedLabel("")
        self.title.setObjectName("CardTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.subtitle = ElidedLabel("")
        self.subtitle.setObjectName("CardSub")
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)

    def set_track(self, title: str, artist: str) -> None:
        self.title.setText(title or "")
        self.subtitle.setText(artist or "")
        self.subtitle.setVisible(bool(artist))


class ImmersiveLyricsPage(QWidget):
    """Full-window lyric presentation with only transport controls."""

    back_requested = Signal()
    previous_requested = Signal()
    play_requested = Signal()
    next_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ImmersiveLyricsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 16, 28, 22)
        root.setSpacing(8)
        self.view = LyricsView(presentation="immersive")
        self.view.back_requested.connect(self.back_requested)
        root.addWidget(self.view, 1)
        self.exit_button = self.view.return_button
        self.exit_button.setToolTip("返回主界面，也可按 Esc")
        self.deck = QWidget()
        deck_layout = QVBoxLayout(self.deck)
        deck_layout.setContentsMargins(0, 0, 0, 0)
        deck_layout.setSpacing(8)
        root.addWidget(self.deck)
        self.progress = ListeningProgress()
        deck_layout.addWidget(self.progress)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(16)
        self.time = QLabel("00:00 / 00:00")
        self.time.setMinimumWidth(122)
        controls.addWidget(self.time)
        self.favorite = FavoriteHeartButton()
        self.favorite.setToolTip("喜欢或取消喜欢")
        controls.addWidget(self.favorite)
        controls.addStretch(1)
        self.prev_button = NetEaseTransportButton("prev")
        self.prev_button.setFixedSize(52, 52)
        self.prev_button.clicked.connect(self.previous_requested.emit)
        controls.addWidget(self.prev_button)
        self.play_button = NetEasePlayButton()
        self.play_button.setFixedSize(68, 68)
        self.play_button.setStyleSheet("min-height:68px;max-height:68px;padding:0;border:none;")
        self.play_button.clicked.connect(self.play_requested.emit)
        controls.addWidget(self.play_button)
        self.next_button = NetEaseTransportButton("next")
        self.next_button.setFixedSize(52, 52)
        self.next_button.clicked.connect(self.next_requested.emit)
        controls.addWidget(self.next_button)
        controls.addStretch(1)
        self.mute = ListeningIcon("volume", "静音或恢复音量")
        self.mute.setCheckable(True)
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setAccessibleName("音量")
        self.volume.setFixedWidth(82)
        self.queue = ListeningIcon("queue", "播放队列")
        self.settings = ListeningIcon("settings", "壁纸与外观")
        for button in (self.mute, self.volume, self.queue, self.settings):
            controls.addWidget(button)
        deck_layout.addLayout(controls)
        self.opacity = QGraphicsOpacityEffect(self.deck)
        self.opacity.setOpacity(1)
        self.deck.setGraphicsEffect(self.opacity)
        self.dimmer = QPropertyAnimation(self.opacity, b"opacity", self)
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.setInterval(4200)
        self.idle.timeout.connect(self._dim)
        self.playing = False
        self.auto_dim = True
        for child in (self.view, self.deck, *self.deck.findChildren(QWidget)):
            child.setMouseTracking(True)
            child.installEventFilter(self)
        self.drawer = QListWidget(self)
        self.drawer.setObjectName("ListeningQueue")
        self.drawer.setAccessibleName("当前播放队列")
        self.drawer.setUniformItemSizes(True)
        self.drawer.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.drawer.hide()
        self.drawer_motion = QPropertyAnimation(self.drawer, b"pos", self)
        self.drawer_motion.setDuration(220)
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.activated.connect(self._back)
        self.refresh_icons(False)

    def _back(self):
        if self.drawer.isVisible():
            self.drawer.hide()
            self.view.setFocus()
        else:
            self.back_requested.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.drawer.setGeometry(max(0, self.width() - 386), 80, 354, max(100, self.height() - 254))

    def _fade_controls(self, value):
        if self.dimmer.endValue() == value and self.dimmer.state() == QPropertyAnimation.Running:
            return
        self.dimmer.stop()
        if not self.auto_dim:
            self.opacity.setOpacity(1)
        elif self.opacity.opacity() != value:
            self.dimmer.setStartValue(self.opacity.opacity())
            self.dimmer.setEndValue(value)
            self.dimmer.setDuration(360 if value < 1 else 130)
            self.dimmer.start()

    def _dim(self):
        if self.auto_dim and self.playing and not self.deck.underMouse():
            self._fade_controls(0.34)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.MouseMove, QEvent.KeyPress, QEvent.FocusIn, QEvent.Enter):
            self._wake()
        return super().eventFilter(watched, event)

    def _wake(self):
        self._fade_controls(1.0)
        if self.auto_dim and self.playing and self.isVisible():
            self.idle.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._wake()

    def hideEvent(self, event):
        self.drawer.hide()
        self.drawer_motion.stop()
        self.idle.stop()
        self.dimmer.stop()
        self.opacity.setOpacity(1)
        super().hideEvent(event)

    def refresh_icons(self, playing: bool) -> None:
        if getattr(self, "playing", None) != playing:
            self.playing = playing
            self._wake()
        self.prev_button.update()
        self.next_button.update()
        self.play_button.set_playing(playing)

    def set_enabled(self, *, play: bool, previous: bool, following: bool) -> None:
        self.play_button.setEnabled(bool(play))
        self.prev_button.setEnabled(bool(previous))
        self.next_button.setEnabled(bool(following))


__all__ = ["ImmersiveLyricsPage", "LyricsNarrowTile", "LyricsView"]
