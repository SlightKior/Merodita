"""Smooth discrete mouse-wheel steps without altering native trackpad scrolling."""

from __future__ import annotations

import math

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Qt
from PySide6.QtWidgets import QScrollBar


class SmoothScroll(QObject):
    def __init__(self, bar: QScrollBar) -> None:
        super().__init__(bar)
        self._bar = bar
        self._target = float(bar.value())
        self._position = self._target
        self._direction = 0
        self._applying = False
        self._frame_time = QElapsedTimer()
        self._input_time = QElapsedTimer()
        self._frames = QTimer(self)
        self._frames.setTimerType(Qt.TimerType.PreciseTimer)
        self._frames.setInterval(16)
        self._frames.timeout.connect(self._advance)
        bar.sliderPressed.connect(self.stop)
        bar.rangeChanged.connect(self.stop)
        bar.valueChanged.connect(self._on_bar_changed)

    def scroll(self, distance: float) -> bool:
        value = self._bar.value()
        direction = 1 if distance > 0 else -1
        if (direction > 0 and value >= self._bar.maximum()) or (
            direction < 0 and value <= self._bar.minimum()
        ):
            self.stop()
            return False
        if direction != self._direction:
            self._target = self._position = float(value)
        # Cap accumulated travel so a quick flick does not leave a long queue of
        # unread motion. Reversals always start from the currently visible item.
        limit = max(1, self._bar.pageStep()) * 2
        self._target = max(
            self._bar.minimum(), value - limit,
            min(self._bar.maximum(), value + limit, self._target + distance),
        )
        self._direction = direction
        self._input_time.start()
        # Keep the frame clock running when wheel events arrive faster than paint.
        if not self._frames.isActive() and round(self._target) != value:
            self._frame_time.start()
            self._frames.start()
        return True

    def stop(self, *_args) -> None:
        self._frames.stop()
        self._target = self._position = float(self._bar.value())
        self._direction = 0

    def _advance(self) -> None:
        elapsed = self._frame_time.restart()
        if self._input_time.elapsed() >= 140:
            self._position = self._target
        else:
            self._position += (self._target - self._position) * (1 - math.exp(-elapsed / 38))
        value = round(self._position)
        self._applying = True
        try:
            self._bar.setValue(value)
        finally:
            self._applying = False
        if value == round(self._target):
            self._position = self._target
            self._frames.stop()

    def _on_bar_changed(self, _value: int) -> None:
        if not self._applying:
            self.stop()
