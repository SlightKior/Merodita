"""顶部 Crossfeed 预设和手动参数弹窗。"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QLabel,
    QVBoxLayout,
)

from ..audio_fx import (
    CROSSFEED_PRESET_VALUES,
    CROSSFEED_PRESETS,
    AudioFxSettings,
    with_preset,
)
from .app_dialogs import FramelessDialog, WindowBar
from .theme import style_combo_popup


class CrossfeedDialog(FramelessDialog):
    def __init__(self, fx: AudioFxSettings, parent=None) -> None:
        super().__init__(parent)
        self._base = fx
        self.setWindowTitle("Crossfeed 交叉馈送")
        self.setMinimumSize(540, 470)
        self.setModal(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(14)
        self.window_bar = WindowBar(self, "Crossfeed 交叉馈送")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        panel = QFrame()
        panel.setObjectName("Panel")
        form = QFormLayout(panel)
        form.setContentsMargins(20, 18, 20, 18)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(14)

        self.preset_combo = QComboBox()
        for key, label in CROSSFEED_PRESETS:
            self.preset_combo.addItem(label, key)
        idx = self.preset_combo.findData(fx.crossfeed_preset)
        self.preset_combo.setCurrentIndex(idx if idx >= 0 else 0)
        style_combo_popup(self.preset_combo)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        form.addRow("预设", self.preset_combo)

        self.level_spin = QDoubleSpinBox()
        self.level_spin.setRange(-30.0, 0.0)
        self.level_spin.setDecimals(1)
        self.level_spin.setSingleStep(0.5)
        self.level_spin.setSuffix(" dB")
        self.level_spin.setValue(fx.crossfeed_level_db)
        self.level_spin.setToolTip("对侧声道送入本声道的电平，越低越轻微")
        form.addRow("交叉电平", self.level_spin)

        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setRange(0.0, 2.0)
        self.delay_spin.setDecimals(2)
        self.delay_spin.setSingleStep(0.05)
        self.delay_spin.setSuffix(" ms")
        self.delay_spin.setValue(fx.crossfeed_delay_ms)
        form.addRow("延迟", self.delay_spin)

        self.cutoff_spin = QDoubleSpinBox()
        self.cutoff_spin.setRange(500.0, 20000.0)
        self.cutoff_spin.setDecimals(0)
        self.cutoff_spin.setSingleStep(100.0)
        self.cutoff_spin.setSuffix(" Hz")
        self.cutoff_spin.setValue(fx.crossfeed_cutoff_hz)
        form.addRow("低通截止", self.cutoff_spin)
        root.addWidget(panel)

        note = QLabel(
            "Crossfeed 把对侧声道经过延迟和低通后混入本耳，减轻耳机上的硬左右分离感。"
            "预设会固定一组参数；选择“手动”可自行调整。设置对 A/B 原声和补偿声同时生效。"
        )
        note.setObjectName("DialogMuted")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        if ok is not None:
            ok.setText("应用")
        cancel = buttons.button(QDialogButtonBox.Cancel)
        if cancel is not None:
            cancel.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._update_fields()

    def _on_preset_changed(self, _index: int) -> None:
        preset = str(self.preset_combo.currentData() or "off")
        if preset in CROSSFEED_PRESET_VALUES:
            level, delay, cutoff = CROSSFEED_PRESET_VALUES[preset]
            self.level_spin.setValue(level)
            self.delay_spin.setValue(delay)
            self.cutoff_spin.setValue(cutoff)
        self._update_fields()

    def _update_fields(self) -> None:
        manual = self.preset_combo.currentData() == "manual"
        for widget in (self.level_spin, self.delay_spin, self.cutoff_spin):
            widget.setEnabled(manual)

    def value(self) -> AudioFxSettings:
        preset = str(self.preset_combo.currentData() or "off")
        return replace(
            self._base,
            crossfeed_preset=preset,
            crossfeed_level_db=float(self.level_spin.value()),
            crossfeed_delay_ms=float(self.delay_spin.value()),
            crossfeed_cutoff_hz=float(self.cutoff_spin.value()),
        )
