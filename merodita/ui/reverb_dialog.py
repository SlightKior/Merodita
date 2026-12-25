"""顶部空间混响选项和干湿比弹窗。"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
)

from ..audio_fx import (
    DEFAULT_REVERB_MIX,
    REVERB_PRESETS,
    REVERB_RECOMMENDED_MIX,
    AudioFxSettings,
)
from .app_dialogs import FramelessDialog, WindowBar
from .theme import style_combo_popup


class ReverbDialog(FramelessDialog):
    def __init__(self, fx: AudioFxSettings, parent=None) -> None:
        super().__init__(parent)
        self._base = fx
        self.setWindowTitle("空间混响")
        self.setMinimumSize(560, 420)
        self.setModal(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(14)
        self.window_bar = WindowBar(self, "空间混响")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        panel = QFrame()
        panel.setObjectName("Panel")
        form = QFormLayout(panel)
        form.setContentsMargins(20, 18, 20, 18)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(16)

        self.preset_combo = QComboBox()
        for key, label in REVERB_PRESETS:
            self.preset_combo.addItem(label, key)
        index = self.preset_combo.findData(fx.reverb_preset)
        self.preset_combo.setCurrentIndex(index if index >= 0 else 0)
        self._last_preset = str(fx.reverb_preset)
        style_combo_popup(self.preset_combo)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        form.addRow("空间类型", self.preset_combo)

        mix_row = QHBoxLayout()
        self.mix_slider = QSlider(Qt.Horizontal)
        self.mix_slider.setRange(0, 100)
        self.mix_slider.setSingleStep(1)
        self.mix_slider.setPageStep(5)
        self.mix_slider.setValue(int(round(float(fx.reverb_mix) * 100.0)))
        self.mix_value = QLabel(f"{self.mix_slider.value()}%")
        self.mix_value.setMinimumWidth(46)
        self.mix_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.mix_slider.valueChanged.connect(self._on_mix_changed)
        mix_row.addWidget(self.mix_slider, 1)
        mix_row.addWidget(self.mix_value)
        form.addRow("干湿比", mix_row)
        root.addWidget(panel)

        note = QLabel(
            "干（Dry）是原声，湿（Wet）是空间混响声。0% 只有原声，100% 只有混响。"
            "平时建议 15% 到 20%；超过 50% 会明显像在浴室里听歌。"
            "户外场景会自动使用较长预延迟、柔和低通和更低的推荐湿声，避免澡堂感。"
            "空间混响会同时作用于 A/B 两个版本。"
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
        self._update_state()

    def _on_mix_changed(self, value: int) -> None:
        self.mix_value.setText(f"{int(value)}%")

    def _on_preset_changed(self, *_args) -> None:
        preset = str(self.preset_combo.currentData() or "off")
        if preset in REVERB_RECOMMENDED_MIX:
            self.mix_slider.setValue(int(round(REVERB_RECOMMENDED_MIX[preset] * 100.0)))
        elif self._last_preset in REVERB_RECOMMENDED_MIX:
            previous_mix = int(round(REVERB_RECOMMENDED_MIX[self._last_preset] * 100.0))
            if self.mix_slider.value() == previous_mix:
                self.mix_slider.setValue(int(round(DEFAULT_REVERB_MIX * 100.0)))
        self._last_preset = preset
        self._update_state()

    def _update_state(self, *_args) -> None:
        enabled = self.preset_combo.currentData() != "off"
        self.mix_slider.setEnabled(enabled)

    def value(self) -> AudioFxSettings:
        preset = str(self.preset_combo.currentData() or "off")
        return replace(
            self._base,
            reverb_preset=preset,
            reverb_mix=float(self.mix_slider.value()) / 100.0,
        )
