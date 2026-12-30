"""Route mouse-wheel scrolling and protect value controls from accidental edits."""

from __future__ import annotations

from pathlib import Path
from weakref import WeakSet

from shiboken6 import isValid

from PySide6.QtCore import QEvent, QObject, QPointF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractScrollArea, QAbstractSpinBox, QApplication, QComboBox,
    QPlainTextEdit, QScrollArea, QSlider, QTextEdit, QWidget,
)

from .smooth_scroll import SmoothScroll

SETTINGS_KEY = "ui/wheel_changes_values"


class WheelGuard(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled = False
        self.motion_enabled = True
        self._scrolls: WeakSet[SmoothScroll] = WeakSet()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def set_motion_enabled(self, enabled: bool) -> None:
        self.motion_enabled = bool(enabled)
        if not self.motion_enabled:
            for scroll in tuple(self._scrolls):
                if isValid(scroll):
                    scroll.stop()

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Hide and isinstance(watched, QAbstractScrollArea):
            scroll = getattr(watched.verticalScrollBar(), "_wheel_scroll", None)
            if scroll is not None:
                scroll.stop()
        if kind != QEvent.Type.Wheel or not isinstance(watched, QWidget):
            return False

        block_value = not self.enabled and isinstance(watched, (QComboBox, QAbstractSpinBox, QSlider))
        if not block_value and isinstance(watched, (QComboBox, QAbstractSpinBox, QSlider)):
            return False
        owner = watched.parentWidget()
        if not block_value and not (
            isinstance(owner, QAbstractScrollArea) and watched is owner.viewport()
        ):
            return False

        delta = event.angleDelta()
        pixels = event.pixelDelta()
        pixel_scroll = (
            pixels.y() and abs(pixels.y()) >= abs(pixels.x())
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
        )
        wheel_step = (
            event.pixelDelta().isNull()
            and event.phase() == Qt.ScrollPhase.NoScrollPhase
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and delta.y() and abs(delta.y()) >= abs(delta.x())
        )

        area = owner
        while area is not None:
            if isinstance(area, QAbstractScrollArea) and not isinstance(area, (QPlainTextEdit, QTextEdit)):
                if area.window().windowType() == Qt.WindowType.Popup:
                    break
                step = getattr(area, "wheel_notch_pixels", None)
                if wheel_step and (self.motion_enabled or step is not None) and self._scroll_area(
                    area, delta.y(), step
                ):
                    event.accept()
                    return True
                if pixel_scroll and isinstance(area, (QAbstractItemView, QScrollArea)):
                    if (isinstance(area, QAbstractItemView)
                            and area.verticalScrollMode() != QAbstractItemView.ScrollMode.ScrollPerPixel):
                        area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
                    bar = area.verticalScrollBar()
                    scroll = getattr(bar, "_wheel_scroll", None)
                    if scroll is not None:
                        scroll.stop()
                    before = bar.value()
                    bar.setValue(before - pixels.y())
                    if bar.value() != before:
                        event.accept()
                        return True
                    area = area.parentWidget()
                    continue
                if not (wheel_step and self.motion_enabled):
                    scroll = getattr(area.verticalScrollBar(), "_wheel_scroll", None)
                    if scroll is not None:
                        scroll.stop()
                    if block_value:
                        viewport = area.viewport()
                        local = QPointF(viewport.mapFromGlobal(event.globalPosition().toPoint()))
                        forwarded = QWheelEvent(
                            local, event.globalPosition(), event.pixelDelta(), delta,
                            event.buttons(), event.modifiers(), event.phase(), event.inverted(),
                            event.source(), event.pointingDevice(),
                        )
                        forwarded.ignore()
                        QApplication.sendEvent(viewport, forwarded)
                        if forwarded.isAccepted():
                            event.accept()
                            return True
                    else:
                        return False
            area = area.parentWidget()
        if block_value:
            event.ignore()
        return block_value

    def _scroll_area(self, area: QAbstractScrollArea, delta: int, step: int | None) -> bool:
        if isinstance(area, QAbstractItemView):
            if area.verticalScrollMode() != QAbstractItemView.ScrollMode.ScrollPerPixel:
                area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # Abstract scroll areas with custom wheel behavior keep their native event.
        elif not isinstance(area, QScrollArea):
            return False
        bar = area.verticalScrollBar()
        lines = QApplication.wheelScrollLines()
        if not lines or bar.minimum() == bar.maximum():
            return False
        if step is None:
            step = min(bar.pageStep(), max(1, bar.singleStep()) * lines)
        distance = -delta * max(1, step) / 120.0
        if not self.motion_enabled:
            before = bar.value()
            bar.setValue(before + round(distance))
            return bar.value() != before
        scroll = getattr(bar, "_wheel_scroll", None)
        if scroll is None:
            scroll = bar._wheel_scroll = SmoothScroll(bar)
            self._scrolls.add(scroll)
        return scroll.scroll(distance)


_guard: WheelGuard | None = None


def install_wheel_guard(app) -> WheelGuard:
    global _guard
    if _guard is None or _guard.parent() is not app:
        _guard = WheelGuard(app)
        app.installEventFilter(_guard)
    return _guard


def set_wheel_changes_enabled(enabled: bool) -> None:
    if _guard is not None:
        _guard.set_enabled(enabled)


def set_smooth_scroll_enabled(enabled: bool) -> None:
    if _guard is not None:
        _guard.set_motion_enabled(enabled)


def wheel_changes_enabled() -> bool:
    return bool(_guard is not None and _guard.enabled)


def load_wheel_setting(settings_path: Path | str) -> bool:
    value = QSettings(str(settings_path), QSettings.IniFormat).value(SETTINGS_KEY, False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)
