"""防止鼠标滚轮误改下拉框、数值框和滑块。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QSlider

SETTINGS_KEY = "ui/wheel_changes_values"


class WheelGuard(QObject):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled = False

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def eventFilter(self, watched, event) -> bool:
        if (
            not self.enabled
            and event.type() == QEvent.Wheel
            and isinstance(watched, (QComboBox, QAbstractSpinBox, QSlider))
        ):
            event.ignore()
            return True
        return super().eventFilter(watched, event)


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


def wheel_changes_enabled() -> bool:
    return bool(_guard is not None and _guard.enabled)


def load_wheel_setting(settings_path: Path | str) -> bool:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    value = settings.value(SETTINGS_KEY, False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)
