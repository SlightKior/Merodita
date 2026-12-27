"""主舞台的歌词显示：逐行滚动、静态歌词和无歌词荒原。"""

from __future__ import annotations

import bisect
import math
import time

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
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
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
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
from .theme import COLORS
from .widgets import ElidedLabel, make_transport_icon, ui_font


def _ease_out_cubic(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return 1.0 - (1.0 - value) ** 3


def _ease_in_out(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


class LyricsView(QWidget):
    """Theme-aware lyric stage. Clicking it returns to the album cover."""

    back_requested = Signal()

    def __init__(
        self, parent: QWidget | None = None, *, presentation: str = "standard"
    ) -> None:
        super().__init__(parent)
        self._presentation = (
            presentation if presentation in {"compact", "standard", "immersive"} else "standard"
        )
        self.setObjectName("LyricsView")
        self.setProperty("presentation", self._presentation)
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(
            "沉浸歌词，点击或按 Esc 退出" if self._presentation == "immersive" else "歌词，点击返回专辑封面"
        )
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
        self._visual_from = 0.0
        self._visual_to = 0.0
        self._visual_started = 0.0
        self._animating = False
        self._dwell_ms = KAOMOJI_DWELL_DEFAULT_MS
        self._kaomoji_index = 0
        self._kaomoji_phase_started = time.monotonic()
        self._kaomoji_transition_started: float | None = None
        self._kaomoji_from = 0
        self._kaomoji_to = 0
        self._plain_scroll = 0.0
        self._plain_max_scroll = 0.0
        self._cover_path = ""
        self._cover: QPixmap | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_animation_tick)

    def sizeHint(self) -> QSize:
        if self._presentation == "compact":
            return QSize(190, 300)
        return QSize(680, 300)

    def minimumSizeHint(self) -> QSize:
        if self._presentation == "compact":
            return QSize(130, 190)
        return QSize(320, 190)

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
    ) -> None:
        resolved = resolved or ResolvedLyrics()
        if dwell_ms is not None:
            self._dwell_ms = max(
                KAOMOJI_DWELL_MIN_MS, min(KAOMOJI_DWELL_MAX_MS, int(dwell_ms))
            )
        self._title = title or ""
        self._artist = artist or ""
        self._source_label = resolved.source_label if resolved.has_content else ""
        self._track_id = track_id
        cover_path = cover_path or ""
        if cover_path != self._cover_path:
            self._cover_path = cover_path
            self._cover = QPixmap(cover_path) if cover_path else None
            if self._cover is not None and self._cover.isNull():
                self._cover = None
        signature = (track_id, resolved.raw, int(resolved.offset_ms))
        if signature != self._signature:
            self._signature = signature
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
        old = self._current_index
        self._current_index = index
        target = float(index) if index >= 0 else -0.8
        now = time.monotonic()
        if animate and old != -1 and self.isVisible():
            self._visual_from = self._visual_index
            self._visual_to = target
            self._visual_started = now
            self._animating = True
        else:
            self._visual_index = target
            self._animating = False
        self._sync_timer()
        self.update()

    def _sync_timer(self) -> None:
        if not self.isVisible():
            self._timer.stop()
            return
        needs_tick = (self._timed and self._animating) or not self._lines
        interval = (
            16
            if (self._timed and self._animating)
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
        if self._timed and self._animating:
            progress = (now - self._visual_started) / 0.24
            eased = _ease_out_cubic(progress)
            self._visual_index = self._visual_from + (
                self._visual_to - self._visual_from
            ) * eased
            changed = True
            if progress >= 1.0:
                self._visual_index = self._visual_to
                self._animating = False
        elif not self._lines:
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
            self.update()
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
        self._timer.stop()
        super().hideEvent(event)

    def stop_animation(self) -> None:
        self._timer.stop()

    def _background_path(self, rect: QRectF) -> QPainterPath:
        path = QPainterPath()
        radius = {"compact": 16.0, "standard": 22.0, "immersive": 28.0}[self._presentation]
        path.addRoundedRect(rect, radius, radius)
        return path

    def _paint_background(self, painter: QPainter) -> None:
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = self._background_path(rect)
        painter.save()
        painter.setClipPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        panel = QColor(COLORS["panel"])
        panel.setAlpha(215)
        painter.fillPath(path, panel)
        if self._cover is not None:
            target = rect.toRect()
            scaled = self._cover.scaled(
                target.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.setOpacity({"compact": 0.10, "standard": 0.13, "immersive": 0.16}[self._presentation])
            painter.drawPixmap(
                round(rect.center().x() - scaled.width() / 2.0),
                round(rect.center().y() - scaled.height() / 2.0),
                scaled,
            )
            painter.setOpacity(1.0)
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        start = QColor(COLORS["panel"])
        start.setAlpha(225)
        middle = QColor(COLORS["sidebar"])
        middle.setAlpha(160)
        end = QColor(COLORS["sidebar_alt"])
        end.setAlpha(115)
        gradient.setColorAt(0.0, start)
        gradient.setColorAt(0.55, middle)
        gradient.setColorAt(1.0, end)
        painter.fillPath(path, QBrush(gradient))
        glow = QRadialGradient(
            QPointF(rect.right() - rect.width() * 0.14, rect.top() + rect.height() * 0.1),
            max(160.0, rect.width() * 0.5),
        )
        accent = QColor(COLORS["accent"])
        accent.setAlpha(48)
        clear = QColor(accent)
        clear.setAlpha(0)
        glow.setColorAt(0.0, accent)
        glow.setColorAt(1.0, clear)
        painter.fillPath(path, QBrush(glow))
        painter.restore()
        border = QColor(COLORS["border"])
        border.setAlpha(190)
        painter.setPen(QPen(border, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _paint_header(self, painter: QPainter, rect: QRectF) -> None:
        compact = self._presentation == "compact"
        immersive = self._presentation == "immersive"
        margin = 14.0 if compact else (34.0 if immersive else 24.0)
        top = rect.top() + (10.0 if compact else (22.0 if immersive else 17.0))
        height = 24.0 if compact else 26.0
        badge_text = self._source_label or "歌词"
        badge_font = ui_font(8.0 if compact else 8.6, bold=True)
        badge_metrics = QFontMetrics(badge_font)
        badge_width = badge_metrics.horizontalAdvance(badge_text) + (18.0 if compact else 24.0)
        badge_rect = QRectF(rect.left() + margin, top, badge_width, height)
        accent = QColor(COLORS["accent"])
        accent.setAlpha(48)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(badge_rect, 13.0, 13.0)
        painter.setFont(badge_font)
        painter.setPen(QColor(COLORS["accent"]))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)

        hint = (
            "Esc 退出"
            if immersive
            else ("返回封面" if compact else "点击返回封面")
        )
        hint_font = ui_font(7.8 if compact else 8.4)
        hint_width = QFontMetrics(hint_font).horizontalAdvance(hint)
        hint_rect = QRectF(
            rect.right() - margin - hint_width - 8.0,
            top,
            hint_width + 8.0,
            height,
        )
        muted = QColor(COLORS["text_muted"])
        muted.setAlpha(205)
        painter.setFont(hint_font)
        painter.setPen(muted)
        painter.drawText(hint_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, hint)

        if self._title and not compact:
            info = self._title + (f"  {self._artist}" if self._artist else "")
            info_left = badge_rect.right() + 13.0
            info_right = hint_rect.left() - 16.0
            if info_right - info_left > 50.0:
                info_font = ui_font(9.1)
                metrics = QFontMetrics(info_font)
                info = metrics.elidedText(info, Qt.TextElideMode.ElideRight, int(info_right - info_left))
                painter.setFont(info_font)
                info_color = QColor(COLORS["text"])
                info_color.setAlpha(205)
                painter.setPen(info_color)
                painter.drawText(
                    QRectF(info_left, top, info_right - info_left, height),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    info,
                )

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
        return ui_font(point_size, bold=bold)

    def _measure_parts(
        self, text: str, width: float, weight: float, compact: bool
    ) -> list[tuple[str, QFont, QFontMetrics, int, bool]]:
        if compact:
            large, small = 13.4, 9.0
        elif self._presentation == "immersive":
            large, small = 27.0, 12.5
        else:
            large, small = 19.5, 10.5
        active_size = small + (large - small) * (weight**1.25)
        result: list[tuple[str, QFont, QFontMetrics, int, bool]] = []
        for index, part in enumerate(text.split("\n")):
            primary = index == 0
            if primary:
                font = self._line_font(active_size, weight > 0.32)
            else:
                font = self._line_font(max(8.8, active_size * 0.64), False)
            metrics = QFontMetrics(font)
            height = metrics.boundingRect(
                QRect(0, 0, max(1, int(width)), 4000),
                int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter),
                part,
            ).height()
            result.append((part, font, metrics, max(height, metrics.height()), primary))
        return result

    def _line_height(
        self, text: str, width: float, weight: float, compact: bool
    ) -> float:
        parts = self._measure_parts(text, width, weight, compact)
        gap = 3.0 if compact else (6.0 if self._presentation == "immersive" else 5.0)
        return sum(part[3] for part in parts) + gap * max(0, len(parts) - 1)

    def _draw_lyric_line(
        self,
        painter: QPainter,
        text: str,
        center_x: float,
        center_y: float,
        width: float,
        weight: float,
        compact: bool,
    ) -> float:
        parts = self._measure_parts(text, width, weight, compact)
        gap = 3.0 if compact else (6.0 if self._presentation == "immersive" else 5.0)
        total = sum(part[3] for part in parts) + gap * max(0, len(parts) - 1)
        y = center_y - total / 2.0
        alpha = int(24 + 231 * (max(0.0, weight) ** 2.2))
        for part, font, _metrics, height, primary in parts:
            painter.setFont(font)
            if primary:
                color = QColor(
                    COLORS["text_strong"] if weight > 0.6 else COLORS["text"]
                )
                color.setAlpha(max(0, min(255, alpha)))
            else:
                color = QColor(COLORS["text_muted"])
                color.setAlpha(max(0, min(255, int(alpha * 0.78))))
            painter.setPen(color)
            painter.drawText(
                QRectF(center_x - width / 2.0, y, width, height + 1.0),
                Qt.AlignmentFlag.AlignHCenter
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap,
                part,
            )
            y += height + gap
        return total

    def _paint_timed(self, painter: QPainter, rect: QRectF) -> None:
        mode = self._presentation
        compact = mode == "compact"
        if compact:
            width = max(48.0, rect.width() - 8.0)
        elif mode == "immersive":
            width = max(120.0, min(rect.width() - 160.0, 1240.0))
        else:
            width = min(rect.width() - 112.0, 980.0)
            if width < 120.0:
                width = max(80.0, rect.width() - 40.0)
        center_x = rect.center().x()
        active_index = max(0, min(len(self._lines) - 1, self._current_index))
        active_weight = 1.0 if self._current_index >= 0 else 0.72
        active_height = self._line_height(
            self._lines[active_index].text, width, active_weight, compact
        )
        if compact:
            minimum_step, extra, reach = 50.0, 18.0, 1.8
        elif mode == "immersive":
            minimum_step, extra, reach = 98.0, 44.0, 2.75
        else:
            minimum_step, extra, reach = 70.0, 32.0, 2.35
        step = max(minimum_step, active_height + extra)
        visual = self._visual_index
        painter.save()
        painter.setClipRect(rect.adjusted(0.0, -5.0, 0.0, 5.0))
        span = max(1, int(math.ceil(reach)))
        first = max(0, int(math.floor(visual)) - span)
        last = min(len(self._lines), int(math.ceil(visual)) + span + 1)
        for index in range(first, last):
            distance = abs(index - visual)
            if distance >= reach:
                continue
            raw_weight = 1.0 - distance / reach
            weight = raw_weight * raw_weight * (3.0 - 2.0 * raw_weight)
            center_y = rect.center().y() + (index - visual) * step
            self._draw_lyric_line(
                painter,
                self._lines[index].text,
                center_x,
                center_y,
                width,
                weight,
                compact,
            )
        painter.restore()

    def _plain_font(self) -> QFont:
        if self._presentation == "compact":
            return ui_font(9.2)
        if self._presentation == "immersive":
            return ui_font(14.0)
        return ui_font(11.6)

    def _plain_layout(self, width: float) -> tuple[list[tuple[str, float, float]], float]:
        font = self._plain_font()
        metrics = QFontMetrics(font)
        gap = max(8.0, metrics.height() * 0.38)
        entries: list[tuple[str, float, float]] = []
        y = 0.0
        for line in self._lines:
            height = metrics.boundingRect(
                QRect(0, 0, max(1, int(width)), 4000),
                int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter),
                line.text,
            ).height()
            height = max(height, metrics.height())
            entries.append((line.text, y, height))
            y += height + gap
        return entries, max(0.0, y - gap)

    def _paint_plain(self, painter: QPainter, rect: QRectF) -> None:
        if self._presentation == "compact":
            width = max(40.0, rect.width() - 12.0)
        elif self._presentation == "immersive":
            width = max(120.0, min(rect.width() - 160.0, 1120.0))
        else:
            width = min(rect.width() - 120.0, 900.0)
            if width < 120.0:
                width = max(80.0, rect.width() - 48.0)
        entries, total = self._plain_layout(width)
        viewport = rect.adjusted(0.0, 8.0, 0.0, -10.0)
        self._plain_max_scroll = max(0.0, total - viewport.height() + 8.0)
        self._plain_scroll = max(0.0, min(self._plain_max_scroll, self._plain_scroll))
        font = self._plain_font()
        painter.setFont(font)
        color = QColor(COLORS["text"])
        color.setAlpha(225)
        painter.setPen(color)
        painter.save()
        painter.setClipRect(viewport)
        left = rect.center().x() - width / 2.0
        for text, y, height in entries:
            draw_y = viewport.top() + y - self._plain_scroll
            if draw_y + height < viewport.top() - 8.0 or draw_y > viewport.bottom() + 8.0:
                continue
            painter.drawText(
                QRectF(left, draw_y, width, height + 1.0),
                Qt.AlignmentFlag.AlignHCenter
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
        outer = QRectF(self.rect()).adjusted(0.0, 0.0, 0.0, 0.0)
        self._paint_header(painter, outer)
        if self._presentation == "compact":
            content = QRectF(
                outer.left() + 7.0,
                outer.top() + 40.0,
                outer.width() - 14.0,
                max(40.0, outer.height() - 48.0),
            )
        elif self._presentation == "immersive":
            content = QRectF(
                outer.left() + 34.0,
                outer.top() + 68.0,
                outer.width() - 68.0,
                max(40.0, outer.height() - 100.0),
            )
        else:
            content = QRectF(
                outer.left() + 16.0,
                outer.top() + 50.0,
                outer.width() - 32.0,
                max(40.0, outer.height() - 60.0),
            )
        if not self._lines:
            self._paint_empty(painter, content)
        elif self._timed:
            self._paint_timed(painter, content)
        else:
            self._paint_plain(painter, content)
        painter.end()

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        delta = event.angleDelta().y()
        if not self._lines:
            if delta:
                self._advance_kaomoji(-1 if delta > 0 else 1)
                event.accept()
                return
        elif not self._timed:
            if delta:
                self._plain_scroll = max(
                    0.0,
                    min(
                        self._plain_max_scroll,
                        self._plain_scroll - (delta / 120.0) * 52.0,
                    ),
                )
                self.update()
                event.accept()
                return
        event.ignore()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            if (
                self._lines
                and not self._timed
                and self._plain_max_scroll > 0.0
                and event.position().x() >= self.width() - 24.0
            ):
                return
            self.back_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
            Qt.Key.Key_Escape,
        ):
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
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addStretch(1)
        self.exit_button = QPushButton("退出沉浸  Esc")
        self.exit_button.setObjectName("ImmersiveExitButton")
        self.exit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.exit_button.setToolTip("退出沉浸歌词，返回专辑封面")
        self.exit_button.setAccessibleName("退出沉浸  Esc")
        self.exit_button.clicked.connect(self.back_requested.emit)
        top.addWidget(self.exit_button)
        root.addLayout(top)
        self.view = LyricsView(presentation="immersive")
        self.view.back_requested.connect(self.back_requested)
        root.addWidget(self.view, 1)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(22)
        controls.addStretch(1)
        self.prev_button = QPushButton()
        self.prev_button.setObjectName("ImmersiveTransportButton")
        self.prev_button.setFixedSize(46, 46)
        self.prev_button.setIconSize(QSize(24, 24))
        self.prev_button.setAccessibleName("上一首")
        self.prev_button.setToolTip("上一首")
        self.prev_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_button.clicked.connect(self.previous_requested.emit)
        controls.addWidget(self.prev_button)
        self.play_button = QPushButton()
        self.play_button.setObjectName("ImmersivePlayButton")
        self.play_button.setFixedSize(62, 62)
        self.play_button.setIconSize(QSize(30, 30))
        self.play_button.setAccessibleName("播放或暂停")
        self.play_button.setToolTip("播放或暂停")
        self.play_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_button.clicked.connect(self.play_requested.emit)
        controls.addWidget(self.play_button)
        self.next_button = QPushButton()
        self.next_button.setObjectName("ImmersiveTransportButton")
        self.next_button.setFixedSize(46, 46)
        self.next_button.setIconSize(QSize(24, 24))
        self.next_button.setAccessibleName("下一首")
        self.next_button.setToolTip("下一首")
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.clicked.connect(self.next_requested.emit)
        controls.addWidget(self.next_button)
        controls.addStretch(1)
        root.addLayout(controls)
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.activated.connect(self.back_requested.emit)
        self.refresh_icons(False)

    def refresh_icons(self, playing: bool) -> None:
        self.prev_button.setIcon(
            make_transport_icon("prev", COLORS.get("transport", COLORS["text"]))
        )
        self.next_button.setIcon(
            make_transport_icon("next", COLORS.get("transport", COLORS["text"]))
        )
        self.play_button.setIcon(
            make_transport_icon(
                "pause" if playing else "play", COLORS["accent_text"]
            )
        )

    def set_enabled(self, *, play: bool, previous: bool, following: bool) -> None:
        self.play_button.setEnabled(bool(play))
        self.prev_button.setEnabled(bool(previous))
        self.next_button.setEnabled(bool(following))


__all__ = ["ImmersiveLyricsPage", "LyricsNarrowTile", "LyricsView"]
