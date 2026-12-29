"""The Merodita 4.6.0 Ambitus environment-sound workspace."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..ambient import (
    ALLOWED_RECORDING_SUFFIXES,
    DEFAULT_LEVEL,
    MAX_LAYERS,
    MAX_TIMER_MINUTES,
    MIN_INTERVAL_S,
    MAX_INTERVAL_S,
    AmbientError,
    AmbientLayer,
    AmbientMix,
    AmbientNameConflict,
    AmbientSource,
    AmbientStore,
    format_duration,
)
from ..ambient_audio import AmbientAudioEngine
from ..paths import package_asset
from .app_dialogs import AppMessageBox, ask_text
from .theme import COLORS, is_light_theme, style_combo_popup
from .widgets import TriangleSpinBox


def _rgba(color: str | QColor, alpha: int) -> str:
    value = QColor(color)
    return f"rgba({value.red()},{value.green()},{value.blue()},{int(alpha)})"


def _mix_content_key(mix: AmbientMix) -> tuple:
    return (
        mix.name,
        int(mix.art),
        int(mix.master),
        tuple(
            (
                layer.source,
                int(layer.level),
                int(layer.pan),
                bool(layer.muted),
                bool(layer.solo),
                layer.mode,
                None if layer.interval_min_s is None else round(float(layer.interval_min_s), 3),
                None if layer.interval_max_s is None else round(float(layer.interval_max_s), 3),
            )
            for layer in mix.layers
        ),
    )


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class _AtlasCache:
    """Crop-on-demand scene-art cache keyed by rect and exact Qt pixel size."""

    def __init__(self) -> None:
        self.source = QPixmap(str(package_asset("ambient/scenes.png")))
        self.cache: dict[tuple, QPixmap] = {}

    def invalidate(self) -> None:
        self.cache.clear()

    def pixmap(self, rect: tuple[int, int, int, int], width: int, height: int) -> QPixmap:
        width, height = max(1, int(width)), max(1, int(height))
        key = (tuple(rect), width, height)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        if self.source.isNull():
            result = QPixmap(width, height)
            result.fill(QColor("#29384a"))
        else:
            base = self.source.copy(QRect(*rect))
            scaled = base.scaled(
                width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
            )
            x = max(0, (scaled.width() - width) // 2)
            y = max(0, (scaled.height() - height) // 2)
            result = scaled.copy(x, y, width, height)
        self.cache[key] = result
        return result


_ATLAS: _AtlasCache | None = None


def ambient_atlas() -> _AtlasCache:
    global _ATLAS
    if _ATLAS is None:
        _ATLAS = _AtlasCache()
    return _ATLAS


def _rounded_path(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


class SceneTileButton(QAbstractButton):
    """Keyboard-focusable image tile with a painted selection ring and tick."""

    def __init__(self, item_id: str, name: str, subtitle: str, rect: tuple[int, int, int, int], parent=None) -> None:
        super().__init__(parent)
        self.item_id = item_id
        self.name = name
        self.subtitle = subtitle
        self.art_rect = tuple(rect)
        self._selected = False
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(86)
        self.setAccessibleName(name + (f"，{subtitle}" if subtitle else ""))
        self.setToolTip(name + (f" · {subtitle}" if subtitle else ""))

    def sizeHint(self) -> QSize:
        return QSize(154, 108)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, 84)

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = bool(selected)
            self.setAccessibleDescription("已选中" if selected else "")
            self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        outer = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        path = _rounded_path(outer, 14)
        painter.save()
        painter.setClipPath(path)
        pixmap = ambient_atlas().pixmap(self.art_rect, int(outer.width()), int(outer.height()))
        painter.drawPixmap(outer.toRect(), pixmap)

        # Soft bottom veil keeps white names readable on bright photographs.
        veil = QLinearGradient(outer.left(), outer.top(), outer.left(), outer.bottom())
        veil.setColorAt(0.0, QColor(8, 16, 28, 6 if not self._hovered else 0))
        veil.setColorAt(0.52, QColor(8, 16, 28, 20))
        veil.setColorAt(1.0, QColor(6, 13, 24, 185))
        painter.fillRect(outer, veil)
        if self._hovered:
            painter.fillRect(outer, QColor(255, 255, 255, 12))
        accent = QColor(COLORS["accent"])

        title_font = QFont(self.font())
        title_font.setBold(True)
        title_font.setPointSize(max(10, title_font.pointSize() + 2))
        painter.setFont(title_font)
        painter.setPen(QColor(6, 13, 24, 155))
        text_rect = outer.adjusted(13, 0, -13, -10)
        painter.drawText(text_rect.translated(0, 1), Qt.AlignLeft | Qt.AlignBottom, self.name)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignBottom, self.name)
        if self.subtitle:
            small = QFont(self.font())
            small.setPointSize(max(8, small.pointSize() - 1))
            painter.setFont(small)
            painter.setPen(QColor(255, 255, 255, 208))
            painter.drawText(
                outer.adjusted(14, 10, -32, -10),
                Qt.AlignLeft | Qt.AlignTop,
                self.subtitle,
            )

        if self._selected:
            badge = QRectF(outer.right() - 34, outer.top() + 10, 24, 24)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(badge)
            tick = QPainterPath()
            tick.moveTo(badge.left() + 6.0, badge.top() + 12.4)
            tick.lineTo(badge.left() + 10.4, badge.top() + 16.7)
            tick.lineTo(badge.left() + 18.0, badge.top() + 8.0)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(accent, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(tick)
        painter.restore()

        if self._selected:
            painter.setPen(QPen(accent, 3.0))
        elif self._hovered or self.hasFocus():
            painter.setPen(QPen(QColor(255, 255, 255, 200), 1.8))
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 48), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        if self.hasFocus():
            inner = QPainterPath()
            inner.addRoundedRect(outer.adjusted(4, 4, -4, -4), 11, 11)
            painter.setPen(QPen(QColor(255, 255, 255, 220), 1.2, Qt.DashLine))
            painter.drawPath(inner)


class AmbientHero(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rect = (3, 3, 506, 335)
        self._title = ""
        self._subtitle = ""
        self.setMinimumHeight(90)
        self.setMaximumHeight(112)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_content(self, rect: tuple[int, int, int, int], title: str, subtitle: str) -> None:
        self._rect = tuple(rect)
        self._title = title
        self._subtitle = subtitle
        self.setAccessibleName(f"{title}。{subtitle}")
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = _rounded_path(rect, 14)
        painter.save()
        painter.setClipPath(path)
        pixmap = ambient_atlas().pixmap(self._rect, max(1, self.width()), max(1, self.height()))
        painter.drawPixmap(0, 0, pixmap)
        veil = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
        veil.setColorAt(0.0, QColor(8, 16, 28, 12))
        veil.setColorAt(0.5, QColor(8, 16, 28, 34))
        veil.setColorAt(1.0, QColor(6, 13, 24, 210))
        painter.fillRect(rect, veil)
        title_font = QFont(self.font())
        title_font.setBold(True)
        title_font.setPointSize(max(12, title_font.pointSize() + 6))
        painter.setFont(title_font)
        metrics = QFontMetrics(title_font)
        title = metrics.elidedText(self._title, Qt.ElideRight, max(40, self.width() - 28))
        painter.setPen(QColor(4, 10, 18, 180))
        painter.drawText(rect.adjusted(15, 0, -13, -11).translated(0, 1), Qt.AlignLeft | Qt.AlignBottom, title)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(rect.adjusted(15, 0, -13, -11), Qt.AlignLeft | Qt.AlignBottom, title)
        if self._subtitle:
            small = QFont(self.font())
            small.setPointSize(max(8, small.pointSize() - 1))
            painter.setFont(small)
            painter.setPen(QColor(255, 255, 255, 215))
            painter.drawText(rect.adjusted(16, 10, -14, -8), Qt.AlignLeft | Qt.AlignTop, self._subtitle)
        painter.restore()
        painter.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)


class AmbientLayerCard(QFrame):
    changed = Signal(str)
    remove_requested = Signal(str)
    relink_requested = Signal(str)

    def __init__(self, layer: AmbientLayer, source: AmbientSource, index: int, parent=None) -> None:
        super().__init__(parent)
        self.layer = layer
        self.source = source
        self.index = index
        self._loading = False
        self.setObjectName("AmbientLayerCard")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(f"第 {index + 1} 层，{source.name}")

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 7, 10, 8)
        root.setSpacing(5)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(5)
        self.title_label = QLabel(source.name)
        self.title_label.setObjectName("AmbientLayerTitle")
        self.kind_label = QLabel(source.kind_label)
        self.kind_label.setObjectName("AmbientLayerKind")
        self.name_label = self.title_label
        header.addWidget(self.title_label)
        header.addWidget(self.kind_label)
        header.addStretch(1)
        self.mute_button = QPushButton("静音")
        self.mute_button.setObjectName("AmbientMiniToggle")
        self.mute_button.setCheckable(True)
        self.mute_button.setToolTip(f"静音：{source.name}")
        self.mute_button.setAccessibleName(f"静音 {source.name}")
        self.mute_button.setAutoDefault(False)
        self.solo_button = QPushButton("独听")
        self.solo_button.setObjectName("AmbientMiniToggle")
        self.solo_button.setCheckable(True)
        self.solo_button.setToolTip(f"只保留独听的声层：{source.name}")
        self.solo_button.setAccessibleName(f"独听 {source.name}")
        self.solo_button.setAutoDefault(False)
        self.remove_button = QPushButton("×")
        self.remove_button.setObjectName("AmbientMiniRemove")
        self.remove_button.setToolTip(f"移除声层：{source.name}")
        self.remove_button.setAccessibleName(f"移除 {source.name}")
        self.remove_button.setFixedWidth(25)
        self.remove_button.setAutoDefault(False)
        header.addWidget(self.mute_button)
        header.addWidget(self.solo_button)
        header.addWidget(self.remove_button)
        root.addLayout(header)

        gains = QHBoxLayout()
        gains.setContentsMargins(0, 0, 0, 0)
        gains.setSpacing(5)
        volume_caption = QLabel("音")
        volume_caption.setObjectName("AmbientMiniLabel")
        volume_caption.setToolTip("声层音量")
        self.level_slider = QSlider(Qt.Horizontal)
        self.level_slider.setObjectName("AmbientLayerSlider")
        self.level_slider.setRange(0, 100)
        self.level_slider.setSingleStep(1)
        self.level_slider.setPageStep(5)
        self.level_slider.setToolTip(f"{source.name} 音量")
        self.level_slider.setAccessibleName(f"{source.name} 音量")
        self.level_spin = TriangleSpinBox()
        self.level_spin.setObjectName("AmbientSpin")
        self.level_spin.setRange(0, 100)
        self.level_spin.setSuffix("%")
        self.level_spin.setToolTip(f"{source.name} 音量（0–100）")
        self.level_spin.setAccessibleName(f"{source.name} 音量数值")
        self.level_spin.setFixedWidth(57)
        pan_caption = QLabel("像")
        pan_caption.setObjectName("AmbientMiniLabel")
        pan_caption.setToolTip("声像：负数向左，正数向右")
        self.pan_slider = QSlider(Qt.Horizontal)
        self.pan_slider.setObjectName("AmbientLayerSlider")
        self.pan_slider.setRange(-100, 100)
        self.pan_slider.setSingleStep(1)
        self.pan_slider.setPageStep(10)
        self.pan_slider.setToolTip(f"{source.name} 声像：负数向左，正数向右")
        self.pan_slider.setAccessibleName(f"{source.name} 声像")
        self.pan_spin = TriangleSpinBox()
        self.pan_spin.setObjectName("AmbientSpin")
        self.pan_spin.setRange(-100, 100)
        self.pan_spin.setToolTip(f"{source.name} 声像（-100 左，0 中，100 右）")
        self.pan_spin.setAccessibleName(f"{source.name} 声像数值")
        self.pan_spin.setFixedWidth(57)
        gains.addWidget(volume_caption)
        gains.addWidget(self.level_slider, 1)
        gains.addWidget(self.level_spin)
        gains.addSpacing(2)
        gains.addWidget(pan_caption)
        gains.addWidget(self.pan_slider, 1)
        gains.addWidget(self.pan_spin)
        root.addLayout(gains)

        self.options_widget = QWidget()
        self.options_widget.setObjectName("AmbientLayerOptions")
        options = QHBoxLayout(self.options_widget)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(5)
        self.options_layout = options
        if source.builtin and source.is_event:
            options.addWidget(self._caption("随机事件 · 每"))
            self.low_spin = self._interval_spin(-1, float(layer.interval_min_s or source.interval_min_s))
            high_default = float(layer.interval_max_s or source.interval_max_s)
            self.high_spin = self._interval_spin(-1, high_default)
            options.addWidget(self.low_spin)
            options.addWidget(self._caption("–"))
            options.addWidget(self.high_spin)
            options.addWidget(self._caption("秒，第一次延后"))
            self.mode_combo = None
            self.low_spin.valueChanged.connect(self._interval_changed)
            self.high_spin.valueChanged.connect(self._interval_changed)
        elif not source.builtin:
            self.mode_combo = QComboBox()
            self.mode_combo.setObjectName("AmbientModeCombo")
            self.mode_combo.addItem("无缝循环", "loop")
            self.mode_combo.addItem("随机事件", "random")
            self.mode_combo.setToolTip("这段录音如何播放")
            self.mode_combo.setAccessibleName(f"{source.name} 播放方式")
            self.mode_combo.setMinimumWidth(102)
            idx = self.mode_combo.findData(layer.mode or "loop")
            self.mode_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.mode_combo.currentIndexChanged.connect(self._mode_changed)
            style_combo_popup(self.mode_combo)
            options.addWidget(self._caption("播放"))
            options.addWidget(self.mode_combo)
            self.low_spin = self._interval_spin(1, float(layer.interval_min_s or 18.0))
            self.high_spin = self._interval_spin(1, float(layer.interval_max_s or 45.0))
            options.addWidget(self.low_spin)
            options.addWidget(self._caption("–"))
            options.addWidget(self.high_spin)
            options.addWidget(self._caption("秒"))
            self.low_spin.valueChanged.connect(self._interval_changed)
            self.high_spin.valueChanged.connect(self._interval_changed)
            self._set_options_mode()
        else:
            self.mode_combo = None
            self.low_spin = self.high_spin = None
            options.addWidget(self._caption("无缝循环 · 原创合成底声" if source.procedural else "连续底声 · 首尾平滑循环"))
            options.addStretch(1)
        if self.low_spin is not None or not source.builtin:
            root.addWidget(self.options_widget)
        self.missing_widget = QWidget()
        self.missing_widget.setObjectName("AmbientMissingRow")
        missing_layout = QHBoxLayout(self.missing_widget)
        missing_layout.setContentsMargins(0, 0, 0, 0)
        missing_label = QLabel("素材缺失 · 其余声层仍可使用")
        missing_label.setObjectName("AmbientWarning")
        self.relink_button = QPushButton("定位替换…")
        self.relink_button.setObjectName("AmbientRelinkButton")
        self.relink_button.setAutoDefault(False)
        self.relink_button.setToolTip(f"为缺失的“{source.name}”重新选择录音")
        self.relink_button.clicked.connect(lambda: self.relink_requested.emit(self.layer.uid))
        missing_layout.addWidget(missing_label)
        missing_layout.addStretch(1)
        missing_layout.addWidget(self.relink_button)
        self.missing_widget.hide()
        root.addWidget(self.missing_widget)
        self._load_from_layer()
        self.mute_button.toggled.connect(self._mute_changed)
        self.solo_button.toggled.connect(self._solo_changed)
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.layer.uid))
        self.level_slider.valueChanged.connect(self._level_slider_changed)
        self.level_spin.valueChanged.connect(self._level_spin_changed)
        self.pan_slider.valueChanged.connect(self._pan_slider_changed)
        self.pan_spin.valueChanged.connect(self._pan_spin_changed)

    def _caption(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("AmbientMiniLabel")
        return label

    def _interval_spin(self, minimum: int, value: float) -> TriangleSpinBox:
        spin = TriangleSpinBox()
        spin.setObjectName("AmbientIntervalSpin")
        spin.setRange(minimum, int(MAX_INTERVAL_S))
        spin.setValue(max(0 if minimum < 0 else 1, int(round(value))))
        spin.setAccessibleName(f"{self.source.name} 随机事件间隔")
        spin.setFixedWidth(54)
        return spin

    def _load_from_layer(self) -> None:
        self._loading = True
        try:
            self.level_slider.setValue(int(self.layer.level))
            self.level_spin.setValue(int(self.layer.level))
            self.pan_slider.setValue(int(self.layer.pan))
            self.pan_spin.setValue(int(self.layer.pan))
            self.mute_button.setChecked(bool(self.layer.muted))
            self.solo_button.setChecked(bool(self.layer.solo))
            self._update_pan_tooltip()
        finally:
            self._loading = False

    def _update_pan_tooltip(self) -> None:
        value = int(self.layer.pan)
        text = "居中" if value == 0 else (f"左 {abs(value)}%" if value < 0 else f"右 {value}%")
        self.pan_slider.setToolTip(f"{self.source.name} 声像：{text}（负数向左，正数向右）")
        self.pan_spin.setToolTip(f"{self.source.name} 声像：{text}（-100 左，0 中，100 右）")

    def set_missing(self, missing: bool) -> None:
        self.missing_widget.setVisible(bool(missing))

    def _emit_changed(self) -> None:
        if not self._loading:
            self.changed.emit(self.layer.uid)

    def _mute_changed(self, checked: bool) -> None:
        self.layer.muted = bool(checked)
        self._emit_changed()

    def _solo_changed(self, checked: bool) -> None:
        self.layer.solo = bool(checked)
        self._emit_changed()

    def _level_slider_changed(self, value: int) -> None:
        self.layer.level = int(value)
        if self.level_spin.value() != value:
            self._loading = True
            try:
                self.level_spin.setValue(int(value))
            finally:
                self._loading = False
        self._emit_changed()

    def _level_spin_changed(self, value: int) -> None:
        self.layer.level = int(value)
        if self.level_slider.value() != value:
            self._loading = True
            try:
                self.level_slider.setValue(int(value))
            finally:
                self._loading = False
        self._emit_changed()

    def _pan_slider_changed(self, value: int) -> None:
        self.layer.pan = int(value)
        if self.pan_spin.value() != value:
            self._loading = True
            try:
                self.pan_spin.setValue(int(value))
            finally:
                self._loading = False
        self._update_pan_tooltip()
        self._emit_changed()

    def _pan_spin_changed(self, value: int) -> None:
        self.layer.pan = int(value)
        if self.pan_slider.value() != value:
            self._loading = True
            try:
                self.pan_slider.setValue(int(value))
            finally:
                self._loading = False
        self._update_pan_tooltip()
        self._emit_changed()

    def _mode_changed(self, _index: int) -> None:
        if self._loading or self.mode_combo is None or self.layer is None:
            return
        self.layer.mode = str(self.mode_combo.currentData() or "loop")
        if self.low_spin is not None and self.high_spin is not None:
            if self.layer.interval_min_s is None:
                self.layer.interval_min_s = float(self.low_spin.value())
            if self.layer.interval_max_s is None:
                self.layer.interval_max_s = float(max(self.low_spin.value(), self.high_spin.value()))
            self._set_options_mode()
            self._emit_changed()

    def _set_options_mode(self) -> None:
        if self.mode_combo is None or self.low_spin is None or self.high_spin is None:
            return
        random_mode = self.layer.mode == "random"
        self.low_spin.setVisible(random_mode)
        self.high_spin.setVisible(random_mode)
        # Captions are plain labels; hide the separator/unit through their text.
        for label in self.options_widget.findChildren(QLabel, "AmbientMiniLabel"):
            if label.text() in {"–", "秒", "每"}:
                label.setVisible(random_mode)
        if random_mode:
            self.low_spin.setToolTip("随机事件的最短间隔（秒）")
            self.high_spin.setToolTip("随机事件的最长间隔（秒）")

    def _interval_changed(self, _value: int) -> None:
        if self._loading or self.low_spin is None or self.high_spin is None:
            return
        low = int(self.low_spin.value())
        high = int(self.high_spin.value())
        if low > high:
            self._loading = True
            try:
                if self.sender() is self.low_spin:
                    self.high_spin.setValue(low)
                    high = low
                else:
                    self.low_spin.setValue(high)
                    low = high
            finally:
                self._loading = False
        self.layer.interval_min_s = float(max(MIN_INTERVAL_S, low))
        self.layer.interval_max_s = float(max(MIN_INTERVAL_S, high))
        self._emit_changed()


class AmbientPage(QFrame):
    output_changed = Signal()
    card_changed = Signal()
    back_requested = Signal()

    def __init__(
        self,
        store: AmbientStore,
        audio: AmbientAudioEngine,
        music_playing_provider: Callable[[], bool] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AmbientPage")
        self.store = store
        self.audio = audio
        self._music_playing_provider = music_playing_provider or (lambda: False)
        self._updating = False
        self._closed = False
        self._filter_mode = 0
        self._selected_category = 0
        self._preview_active = False
        self._timer_deadline: float | None = None
        self._last_timer_gain = 1.0
        self._last_countdown_text = ""
        self._runtime_missing: set[str] = set()
        self._discarded_undo: dict | None = None
        self._layer_cards: dict[str, AmbientLayerCard] = {}
        self._chips_category: int | None = None

        applied = store.effective.clone().normalized_copy(store.sources)
        self._applied = self._materialize_defaults(applied)
        self._draft = self._applied.clone()
        self._draft_enabled = bool(store.enabled)
        self._applied_enabled = bool(store.enabled)
        self._draft_follow = bool(store.follow_music)
        self._applied_follow = bool(store.follow_music)
        self._draft_timer_minutes = int(store.timer_minutes)
        self._applied_timer_minutes = int(store.timer_minutes)
        self._session_running = bool(store.enabled and store.follow_music)
        self._origin = "applied"
        self._base_id = ""
        self._base_is_builtin = False
        for preset in store.catalog.presets:
            if _mix_content_key(self._materialize_defaults(preset.clone())) == _mix_content_key(self._draft):
                self._origin, self._base_id, self._base_is_builtin = "builtin", preset.id, True
                break
        self._applied_origin = self._origin
        self._applied_base_id = self._base_id
        self._applied_base_is_builtin = self._base_is_builtin
        self._selected_category = max(0, min(len(store.catalog.categories) - 1, self._draft.art))

        self._build_ui()
        self._bind_shortcuts()
        self._load_draft_to_controls()
        self._refresh_library()
        self._refresh_all_status()
        self._ticker = QTimer(self)
        self._ticker.setInterval(100)
        self._ticker.timeout.connect(self._tick)
        self._ticker.start()

    # ------------------------------------------------------------------- build
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        title = QLabel("环境声")
        title.setObjectName("AmbientPageTitle")
        subtitle = QLabel("选择场景，或混合最多六层声音。")
        subtitle.setObjectName("AmbientPageSubtitle")
        subtitle.setWordWrap(False)
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box, 1)
        self.saved_combo = QComboBox()
        self.saved_combo.setObjectName("AmbientSavedCombo")
        self.saved_combo.setMinimumWidth(148)
        self.saved_combo.setMaximumWidth(186)
        self.saved_combo.setAccessibleName("我的搭配")
        self.saved_combo.setToolTip("打开一个自己保存的搭配")
        self.saved_combo.activated.connect(self._saved_combo_activated)
        header.addWidget(self.saved_combo)
        self.manage_button = QPushButton("管理 ▾")
        self.manage_button.setObjectName("AmbientManageButton")
        self.manage_button.setAutoDefault(False)
        self.manage_button.setToolTip("新建、复制、改名、删除、导入或导出搭配")
        self.manage_button.clicked.connect(self._show_manage_menu)
        header.addWidget(self.manage_button)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(12)
        root.addLayout(body, 1)

        # ------------------------------------------------------ scene library
        library_panel = QFrame()
        library_panel.setObjectName("AmbientPanel")
        library_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        library = QVBoxLayout(library_panel)
        library.setContentsMargins(15, 12, 15, 12)
        library.setSpacing(8)
        library_head = QHBoxLayout()
        library_title = QLabel("场景库")
        library_title.setObjectName("AmbientSectionTitle")
        library_head.addWidget(library_title)
        library_head.addStretch(1)
        self.library_count_label = QLabel("9 个主题 · 36 套预设")
        self.library_count_label.setObjectName("AmbientMuted")
        library_head.addWidget(self.library_count_label)
        library.addLayout(library_head)

        filters = QHBoxLayout()
        filters.setSpacing(5)
        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: list[QPushButton] = []
        for index, text in enumerate(("全部", "收藏", "我的搭配")):
            button = QPushButton(text)
            button.setObjectName("AmbientFilterButton")
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.TabFocus)
            self.filter_group.addButton(button, index)
            self.filter_buttons.append(button)
            filters.addWidget(button)
        self.filter_buttons[0].setChecked(True)
        self.filter_group.idClicked.connect(self._set_filter)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("AmbientSearch")
        self.search_edit.setPlaceholderText("搜索场景或搭配…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("搜索环境声场景或搭配")
        self.search_edit.setMinimumWidth(118)
        self.search_edit.textChanged.connect(self._search_changed)
        filters.addWidget(self.search_edit, 1)
        library.addLayout(filters)

        self.grid_host = QWidget()
        self.grid_host.setObjectName("AmbientGridHost")
        self.grid_layout = QGridLayout(self.grid_host)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setHorizontalSpacing(9)
        self.grid_layout.setVerticalSpacing(9)
        for column in range(3):
            self.grid_layout.setColumnStretch(column, 1)
        self._grid_items: list[tuple] = []
        self._tiles: list[SceneTileButton] = []
        self.empty_label = QLabel("")
        self.empty_label.setObjectName("AmbientEmpty")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.hide()
        library.addWidget(self.grid_host, 1)
        library.addWidget(self.empty_label, 1)

        self.preset_frame = QFrame()
        self.preset_frame.setObjectName("AmbientPresetFrame")
        preset_layout = QVBoxLayout(self.preset_frame)
        preset_layout.setContentsMargins(0, 2, 0, 0)
        preset_layout.setSpacing(5)
        self.preset_heading = QLabel("雨夜 · 预设")
        self.preset_heading.setObjectName("AmbientPresetHeading")
        preset_layout.addWidget(self.preset_heading)
        self.preset_row = QHBoxLayout()
        self.preset_row.setSpacing(6)
        preset_layout.addLayout(self.preset_row)
        library.addWidget(self.preset_frame)
        self.preset_buttons: list[QPushButton] = []
        body.addWidget(library_panel, 1)

        # ------------------------------------------------------------- mixer
        mixer = QFrame()
        mixer.setObjectName("AmbientMixer")
        mixer.setMinimumWidth(338)
        mixer.setMaximumWidth(360)
        mixer.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        mix = QVBoxLayout(mixer)
        mix.setContentsMargins(15, 12, 15, 12)
        mix.setSpacing(7)
        mix_head = QHBoxLayout()
        mix_head.setSpacing(6)
        mix_title = QLabel("声音搭配")
        mix_title.setObjectName("AmbientSectionTitle")
        mix_head.addWidget(mix_title)
        self.state_badge = QLabel("已应用")
        self.state_badge.setObjectName("AmbientStateBadge")
        self.state_badge.setProperty("state", "clean")
        self.state_badge.setAlignment(Qt.AlignCenter)
        mix_head.addWidget(self.state_badge)
        mix_head.addStretch(1)
        self.favorite_button = QPushButton("♡ 收藏")
        self.favorite_button.setObjectName("AmbientFavorite")
        self.favorite_button.setCheckable(True)
        self.favorite_button.setAutoDefault(False)
        self.favorite_button.setToolTip("收藏／取消收藏当前搭配")
        self.favorite_button.clicked.connect(self._favorite_clicked)
        mix_head.addWidget(self.favorite_button)
        mix.addLayout(mix_head)
        self.hero = AmbientHero()
        mix.addWidget(self.hero)

        master_row = QHBoxLayout()
        master_row.setSpacing(6)
        master_label = QLabel("总量")
        master_label.setObjectName("AmbientFieldLabel")
        self.master_slider = QSlider(Qt.Horizontal)
        self.master_slider.setObjectName("AmbientMasterSlider")
        self.master_slider.setRange(0, 100)
        self.master_slider.setPageStep(5)
        self.master_slider.setAccessibleName("环境声总量")
        self.master_spin = TriangleSpinBox()
        self.master_spin.setObjectName("AmbientSpin")
        self.master_spin.setRange(0, 100)
        self.master_spin.setSuffix("%")
        self.master_spin.setFixedWidth(59)
        self.master_spin.setAccessibleName("环境声总量数值")
        master_row.addWidget(master_label)
        master_row.addWidget(self.master_slider, 1)
        master_row.addWidget(self.master_spin)
        mix.addLayout(master_row)
        self.master_slider.valueChanged.connect(self._master_slider_changed)
        self.master_spin.valueChanged.connect(self._master_spin_changed)

        controls = QFrame()
        controls.setObjectName("AmbientControls")
        control_layout = QVBoxLayout(controls)
        control_layout.setContentsMargins(0, 0, 0, 0)
        control_layout.setSpacing(5)
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.enable_button = QPushButton("启用环境声")
        self.enable_button.setObjectName("AmbientEnableToggle")
        self.enable_button.setCheckable(True)
        self.enable_button.setAutoDefault(False)
        self.enable_button.setToolTip("应用后是否开启环境声")
        self.enable_button.toggled.connect(self._enable_toggled)
        row1.addWidget(self.enable_button)
        self.follow_combo = QComboBox()
        self.follow_combo.setObjectName("AmbientFollowCombo")
        self.follow_combo.addItem("跟随音乐", True)
        self.follow_combo.addItem("独立播放", False)
        self.follow_combo.setToolTip("跟随音乐：音乐播放时淡入、暂停时淡出；独立播放：不受音乐控制")
        self.follow_combo.setAccessibleName("环境声播放方式")
        self.follow_combo.setMinimumWidth(102)
        self.follow_combo.currentIndexChanged.connect(self._follow_changed)
        row1.addWidget(self.follow_combo)
        self.compare_button = QPushButton("暂静环境声")
        self.compare_button.setObjectName("AmbientCompareToggle")
        self.compare_button.setCheckable(True)
        self.compare_button.setAutoDefault(False)
        self.compare_button.setToolTip("暂时静音环境声，只对比纯音乐；不改变当前草稿")
        self.compare_button.toggled.connect(self._compare_toggled)
        row1.addWidget(self.compare_button)
        control_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        timer_label = QLabel("定时")
        timer_label.setObjectName("AmbientMiniLabel")
        row2.addWidget(timer_label)
        self.timer_combo = QComboBox()
        self.timer_combo.setObjectName("AmbientTimerCombo")
        for text, minutes in (
            ("关闭", 0), ("15 分钟", 15), ("30 分钟", 30), ("60 分钟", 60),
            ("90 分钟", 90), ("自定义…", -1),
        ):
            self.timer_combo.addItem(text, minutes)
        self.timer_combo.setAccessibleName("环境声定时关闭")
        self.timer_combo.currentIndexChanged.connect(self._timer_changed)
        row2.addWidget(self.timer_combo)
        self.custom_minutes = TriangleSpinBox()
        self.custom_minutes.setObjectName("AmbientSpin")
        self.custom_minutes.setRange(1, MAX_TIMER_MINUTES)
        self.custom_minutes.setValue(30)
        self.custom_minutes.setSuffix(" 分")
        self.custom_minutes.setFixedWidth(68)
        self.custom_minutes.setToolTip("自定义 1–240 分钟")
        self.custom_minutes.setAccessibleName("自定义定时分钟数")
        self.custom_minutes.valueChanged.connect(self._custom_timer_changed)
        row2.addWidget(self.custom_minutes)
        self.transport_button = QPushButton("独立播放")
        self.transport_button.setObjectName("AmbientTransport")
        self.transport_button.setAutoDefault(False)
        self.transport_button.clicked.connect(self._transport_clicked)
        row2.addWidget(self.transport_button, 1)
        self.countdown_label = QLabel("")
        self.countdown_label.setObjectName("AmbientCountdown")
        row2.addWidget(self.countdown_label)
        control_layout.addLayout(row2)
        mix.addWidget(controls)

        layers_head = QHBoxLayout()
        layers_head.setSpacing(6)
        self.layers_title = QLabel("声层  3 / 6")
        self.layers_title.setObjectName("AmbientFieldLabel")
        layers_head.addWidget(self.layers_title)
        layers_head.addStretch(1)
        self.import_button = QPushButton("导入录音")
        self.import_button.setObjectName("AmbientImportButton")
        self.import_button.setAutoDefault(False)
        self.import_button.setToolTip("导入录音：把本地 WAV、FLAC 或 OGG 录音加入当前草稿")
        self.import_button.clicked.connect(self._import_recording_asked)
        layers_head.addWidget(self.import_button)
        self.add_combo = QComboBox()
        self.add_combo.setObjectName("AmbientAddCombo")
        self.add_combo.setMinimumWidth(124)
        self.add_combo.setAccessibleName("添加环境声声层")
        self.add_combo.activated.connect(self._add_source_activated)
        layers_head.addWidget(self.add_combo)
        mix.addLayout(layers_head)

        self.layer_scroll = QScrollArea()
        self.layer_scroll.setObjectName("AmbientLayerScroll")
        self.layer_scroll.setWidgetResizable(True)
        self.layer_scroll.setFrameShape(QFrame.NoFrame)
        self.layer_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.layer_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.layer_scroll.setMinimumHeight(74)
        self.layer_holder = QWidget()
        self.layer_holder.setObjectName("AmbientLayerHolder")
        self.layer_layout = QVBoxLayout(self.layer_holder)
        self.layer_layout.setContentsMargins(0, 0, 3, 0)
        self.layer_layout.setSpacing(6)
        self.layer_scroll.setWidget(self.layer_holder)
        mix.addWidget(self.layer_scroll, 1)

        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.preview_button = QPushButton("▶ 试听")
        self.preview_button.setObjectName("AmbientPreviewButton")
        self.preview_button.setAutoDefault(False)
        self.preview_button.setToolTip("实时试听当前草稿；不改变已应用的声音")
        self.preview_button.clicked.connect(self._toggle_preview)
        actions.addWidget(self.preview_button)
        self.restore_button = QPushButton("还原")
        self.restore_button.setObjectName("AmbientSecondaryButton")
        self.restore_button.setAutoDefault(False)
        self.restore_button.setToolTip("放弃草稿修改，回到已经应用的设置")
        self.restore_button.clicked.connect(self._restore_clicked)
        actions.addWidget(self.restore_button)
        self.apply_button = QPushButton("应用")
        self.apply_button.setObjectName("AmbientApplyButton")
        self.apply_button.setAutoDefault(False)
        self.apply_button.setToolTip("应用并保存环境声草稿")
        self.apply_button.clicked.connect(self._apply_clicked)
        actions.addWidget(self.apply_button)
        self.save_button = QPushButton("另存搭配")
        self.save_button.setObjectName("AmbientSaveButton")
        self.save_button.setAutoDefault(False)
        self.save_button.setToolTip("把当前草稿保存为我的搭配")
        self.save_button.clicked.connect(self._save_asked)
        actions.addWidget(self.save_button)
        mix.addLayout(actions)
        self.status_label = QLabel("")
        self.status_label.setObjectName("AmbientStatus")
        self.status_label.setWordWrap(False)
        self.status_label.setMinimumHeight(18)
        mix.addWidget(self.status_label)
        body.addWidget(mixer, 0)
        self.mixer = mixer

        self.undo_bar = QFrame()
        self.undo_bar.setObjectName("AmbientUndoBar")
        undolayout = QHBoxLayout(self.undo_bar)
        undolayout.setContentsMargins(12, 5, 8, 5)
        self.undo_label = QLabel("已切换预设，刚才的未保存编辑可撤销")
        self.undo_label.setObjectName("AmbientUndoLabel")
        undolayout.addWidget(self.undo_label, 1)
        self.undo_button = QPushButton("撤销")
        self.undo_button.setObjectName("AmbientUndoButton")
        self.undo_button.setAutoDefault(False)
        self.undo_button.clicked.connect(self._undo_discarded)
        undolayout.addWidget(self.undo_button)
        self.dismiss_undo_button = QPushButton("×")
        self.dismiss_undo_button.setObjectName("AmbientUndoDismiss")
        self.dismiss_undo_button.setAutoDefault(False)
        self.dismiss_undo_button.setToolTip("关闭撤销提示")
        self.dismiss_undo_button.clicked.connect(self._dismiss_undo)
        undolayout.addWidget(self.dismiss_undo_button)
        self.undo_bar.hide()
        root.addWidget(self.undo_bar)
        self.refresh_theme()

    def _bind_shortcuts(self) -> None:
        escape = QShortcut(QKeySequence(Qt.Key_Escape), self)
        escape.setContext(Qt.WidgetWithChildrenShortcut)
        escape.activated.connect(self._escape_pressed)
        self._escape_shortcut = escape

    # -------------------------------------------------------------- theme/css
    def refresh_theme(self) -> None:
        light = is_light_theme()
        text = COLORS["text"]
        muted = COLORS["text_muted"]
        accent = COLORS["accent"]
        accent_hover = COLORS["accent_hover"]
        on_accent = COLORS["accent_text"]
        border = COLORS["border"]
        chip_checked_color = accent if light else on_accent
        chip_checked_bg = _rgba(accent, 28) if light else accent
        surface = QColor(COLORS["paper_light"] if light else COLORS["panel"])
        surface2 = QColor("#FFFFFF") if light else QColor(COLORS["paper"])
        if not light:
            surface = QColor(COLORS["paper"])
            surface2 = surface.lighter(112)
        sheet = f"""
QFrame#AmbientPage {{ background: transparent; border: none; }}
QLabel#AmbientPageTitle {{ color: {text}; font-size: 25px; font-weight: 700; }}
QLabel#AmbientPageSubtitle, QLabel#AmbientMuted {{ color: {muted}; font-size: 12px; }}
QLabel#AmbientSectionTitle {{ color: {text}; font-size: 17px; font-weight: 700; }}
QLabel#AmbientFieldLabel {{ color: {text}; font-size: 12px; font-weight: 600; }}
QLabel#AmbientMiniLabel {{ color: {muted}; font-size: 11px; }}
QLabel#AmbientStatus {{ color: {muted}; font-size: 11px; }}
QLabel#AmbientCountdown {{ color: {accent}; font-size: 11px; font-weight: 600; }}
QFrame#AmbientPanel, QFrame#AmbientMixer {{ background-color: {_rgba(surface, 232 if light else 244)}; border: 1px solid {_rgba(border, 210)}; border-radius: 18px; }}
QFrame#AmbientPresetFrame {{ background: transparent; border: none; }}
QLabel#AmbientPresetHeading {{ color: {text}; font-size: 14px; font-weight: 700; }}
QPushButton#AmbientFilterButton {{ color: {muted}; background: transparent; border: 1px solid transparent; border-radius: 12px; padding: 4px 11px; min-height: 20px; }}
QPushButton#AmbientFilterButton:hover {{ color: {text}; border-color: {border}; }}
QPushButton#AmbientFilterButton:checked {{ color: {on_accent}; background: {accent}; border-color: {accent}; font-weight: 600; }}
QLineEdit#AmbientSearch, QComboBox#AmbientSavedCombo, QComboBox#AmbientAddCombo, QComboBox#AmbientFollowCombo, QComboBox#AmbientTimerCombo, QComboBox#AmbientModeCombo {{ color: {text}; background: {_rgba(surface2, 215 if light else 230)}; border: 1px solid {border}; border-radius: 9px; padding: 4px 8px; min-height: 22px; }}
QLineEdit#AmbientSearch:focus, QComboBox:focus {{ border-color: {accent}; }}
QPushButton#AmbientManageButton {{ color: {text}; background: transparent; border: 1px solid {border}; border-radius: 9px; padding: 5px 10px; }}
QPushButton#AmbientManageButton:hover {{ border-color: {accent}; color: {accent}; }}
QPushButton#AmbientPresetChip {{ color: {muted}; background: {_rgba(surface2, 140 if light else 170)}; border: 1px solid {border}; border-radius: 12px; padding: 10px 10px; min-height: 22px; }}
QPushButton#AmbientPresetChip:hover {{ color: {text}; border-color: {accent}; }}
QPushButton#AmbientPresetChip:checked {{ color: {chip_checked_color}; border: 1.5px solid {accent}; background: {chip_checked_bg}; font-weight: 600; }}
QLabel#AmbientEmpty {{ color: {muted}; font-size: 13px; padding: 26px; }}
QLabel#AmbientStateBadge {{ border-radius: 9px; padding: 2px 8px; font-size: 11px; font-weight: 600; }}
QLabel#AmbientStateBadge[state="clean"] {{ color: {muted}; background: {_rgba(border, 70)}; }}
QLabel#AmbientStateBadge[state="dirty"] {{ color: {COLORS['warning']}; background: {_rgba(COLORS['warning'], 28)}; }}
QLabel#AmbientStateBadge[state="preview"] {{ color: {on_accent}; background: {accent}; }}
QPushButton#AmbientFavorite {{ color: {muted}; background: transparent; border: 1px solid transparent; border-radius: 9px; padding: 3px 6px; }}
QPushButton#AmbientFavorite:hover {{ color: {accent}; border-color: {border}; }}
QPushButton#AmbientFavorite:checked {{ color: {COLORS['danger']}; font-weight: 600; }}
QPushButton#AmbientEnableToggle, QPushButton#AmbientCompareToggle {{ color: {text}; background: transparent; border: 1px solid {border}; border-radius: 8px; padding: 4px 8px; min-height: 22px; font-size: 12px; }}
QPushButton#AmbientEnableToggle:checked {{ color: {on_accent}; background: {accent}; border-color: {accent}; font-weight: 600; }}
QPushButton#AmbientCompareToggle:checked {{ color: {on_accent}; background: {accent_hover}; border-color: {accent_hover}; }}
QPushButton#AmbientTransport {{ color: {accent}; background: {_rgba(accent, 16)}; border: 1px solid {_rgba(accent, 110)}; border-radius: 8px; padding: 4px 8px; min-height: 22px; font-size: 12px; font-weight: 600; }}
QPushButton#AmbientTransport:hover {{ background: {_rgba(accent, 34)}; }}
QPushButton#AmbientTransport:disabled {{ color: {muted}; border-color: {border}; background: transparent; }}
QFrame#AmbientLayerCard {{ background-color: {_rgba(surface2, 180 if light else 205)}; border: 1px solid {_rgba(border, 180)}; border-radius: 12px; }}
QLabel#AmbientLayerTitle {{ color: {text}; font-size: 13px; font-weight: 600; }}
QLabel#AmbientLayerKind {{ color: {muted}; font-size: 10px; }}
QPushButton#AmbientMiniToggle {{ color: {muted}; background: transparent; border: 1px solid {border}; border-radius: 6px; padding: 1px 5px; font-size: 10px; min-height: 19px; }}
QPushButton#AmbientMiniToggle:hover {{ color: {text}; border-color: {accent}; }}
QPushButton#AmbientMiniToggle:checked {{ color: {on_accent}; background: {accent}; border-color: {accent}; }}
QPushButton#AmbientMiniRemove {{ color: {muted}; background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 1px; font-size: 16px; min-height: 19px; }}
QPushButton#AmbientMiniRemove:hover {{ color: {COLORS['danger']}; border-color: {border}; }}
QSpinBox#AmbientSpin, QSpinBox#AmbientIntervalSpin {{ color: {text}; background: {_rgba(surface2, 220 if light else 240)}; border: 1px solid {border}; border-radius: 6px; padding: 2px 4px; min-height: 21px; font-size: 11px; }}
QFrame#AmbientControls {{ background: transparent; border: none; }}
QWidget#AmbientLayerOptions, QWidget#AmbientLayerHolder, QWidget#AmbientGridHost, QWidget#AmbientMissingRow {{ background: transparent; border: none; }}
QScrollArea#AmbientLayerScroll {{ background: transparent; border: none; }}
QScrollArea#AmbientLayerScroll > QWidget > QWidget {{ background: transparent; }}
QLabel#AmbientWarning {{ color: {COLORS['warning']}; font-size: 11px; }}
QPushButton#AmbientRelinkButton {{ color: {accent}; background: transparent; border: 1px solid {accent}; border-radius: 6px; padding: 2px 7px; font-size: 11px; }}
QPushButton#AmbientRelinkButton:hover {{ color: {on_accent}; background: {accent}; }}
QPushButton#AmbientImportButton {{ color: {accent}; background: transparent; border: 1px solid {border}; border-radius: 7px; padding: 3px 7px; min-height: 20px; font-size: 11px; font-weight: 600; }}
QPushButton#AmbientImportButton:hover {{ color: {text}; border-color: {accent}; background: {_rgba(accent, 18)}; }}
QPushButton#AmbientPreviewButton, QPushButton#AmbientApplyButton, QPushButton#AmbientSaveButton, QPushButton#AmbientSecondaryButton {{ border-radius: 9px; padding: 6px 8px; min-height: 28px; font-weight: 600; }}
QPushButton#AmbientPreviewButton {{ color: {on_accent}; background: {accent}; border: 1px solid {accent}; }}
QPushButton#AmbientPreviewButton:hover {{ background: {accent_hover}; border-color: {accent_hover}; }}
QPushButton#AmbientPreviewButton[preview="true"] {{ color: {on_accent}; background: {COLORS['danger']}; border-color: {COLORS['danger']}; }}
QPushButton#AmbientApplyButton, QPushButton#AmbientSaveButton {{ color: {accent}; background: {_rgba(accent, 20)}; border: 1px solid {accent}; }}
QPushButton#AmbientApplyButton:hover, QPushButton#AmbientSaveButton:hover {{ color: {on_accent}; background: {accent}; }}
QPushButton#AmbientApplyButton:disabled, QPushButton#AmbientPreviewButton:disabled, QPushButton#AmbientSaveButton:disabled {{ color: {COLORS['disabled_text']}; background: {COLORS['disabled_bg']}; border-color: {COLORS['disabled_border']}; }}
QPushButton#AmbientSecondaryButton {{ color: {muted}; background: transparent; border: 1px solid {border}; }}
QPushButton#AmbientSecondaryButton:hover {{ color: {text}; border-color: {accent}; }}
QPushButton#AmbientSecondaryButton:disabled {{ color: {COLORS['disabled_text']}; border-color: {COLORS['disabled_border']}; }}
QFrame#AmbientUndoBar {{ background: {_rgba(accent, 24)}; border: 1px solid {_rgba(accent, 100)}; border-radius: 11px; }}
QLabel#AmbientUndoLabel {{ color: {text}; font-size: 12px; }}
QPushButton#AmbientUndoButton {{ color: {accent}; background: transparent; border: none; font-weight: 700; padding: 3px 9px; }}
QPushButton#AmbientUndoButton:hover {{ color: {accent_hover}; }}
QPushButton#AmbientUndoDismiss {{ color: {muted}; background: transparent; border: none; padding: 2px 7px; }}
QSlider#AmbientMasterSlider::groove:horizontal, QSlider#AmbientLayerSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {_rgba(border, 160)}; }}
QSlider#AmbientMasterSlider::sub-page:horizontal, QSlider#AmbientLayerSlider::sub-page:horizontal {{ height: 4px; border-radius: 2px; background: {accent}; }}
QSlider#AmbientMasterSlider::handle:horizontal, QSlider#AmbientLayerSlider::handle:horizontal {{ width: 12px; margin: -5px 0; border-radius: 6px; background: {accent}; border: 1px solid {accent_hover}; }}
QSlider#AmbientLayerSlider::sub-page:horizontal {{ height: 3px; }}
"""
        self.setStyleSheet(sheet)
        for tile in self._tiles:
            tile.update()
        self.hero.update()
        if hasattr(self, "saved_combo"):
            style_combo_popup(self.saved_combo)
        for combo in self.findChildren(QComboBox):
            style_combo_popup(combo)

    # ------------------------------------------------------------- model sync
    def _materialize_defaults(self, mix: AmbientMix) -> AmbientMix:
        result = mix.clone().normalized_copy(self.store.sources)
        for layer in result.layers:
            source = self.store.sources.get(layer.source)
            if source is not None and source.is_event:
                if layer.interval_min_s is None:
                    layer.interval_min_s = float(source.interval_min_s or 9.0)
                if layer.interval_max_s is None:
                    layer.interval_max_s = float(source.interval_max_s or max(layer.interval_min_s or 9.0, 35.0))
            elif source is not None and not source.builtin:
                layer.mode = layer.mode if layer.mode in {"loop", "random"} else "loop"
        return result

    def _signature(self, mix: AmbientMix) -> tuple:
        return _mix_content_key(mix)

    def _dirty(self) -> bool:
        return bool(
            self._signature(self._draft) != self._signature(self._applied)
            or self._draft_enabled != self._applied_enabled
            or self._draft_follow != self._applied_follow
            or self._draft_timer_minutes != self._applied_timer_minutes
        )

    def _active_timer_minutes(self) -> int:
        return self._draft_timer_minutes if self._preview_active else self._applied_timer_minutes

    def _source_for(self, source_id: str) -> AmbientSource:
        return self.store.sources.get(source_id) or AmbientSource(
            id=source_id, name="已缺失的录音", kind="loop", builtin=False
        )

    def _layer_missing(self, layer: AmbientLayer) -> bool:
        if layer.source in self._runtime_missing:
            return True
        source = self.store.sources.get(layer.source)
        if source is None:
            return True
        if source.procedural:
            return False
        if source.is_event:
            return len(self.store.event_files(layer.source)) < max(1, source.variants)
        path = self.store.recording_file(layer.source)
        return path is None or not path.is_file()

    def _target_mix(self) -> AmbientMix:
        return self._draft if self._preview_active else self._applied

    def _current_missing(self) -> list[str]:
        mix = self._target_mix()
        return sorted({layer.source for layer in mix.layers if self._layer_missing(layer)})

    # --------------------------------------------------------------- rendering
    def _load_draft_to_controls(self) -> None:
        self._updating = True
        try:
            self.enable_button.setChecked(self._draft_enabled)
            idx = self.follow_combo.findData(self._draft_follow)
            self.follow_combo.setCurrentIndex(idx if idx >= 0 else 0)
            minutes = int(self._draft_timer_minutes)
            if minutes in {0, 15, 30, 60, 90}:
                self.timer_combo.setCurrentIndex(self.timer_combo.findData(minutes))
                self.custom_minutes.hide()
            else:
                self.timer_combo.setCurrentIndex(self.timer_combo.findData(-1))
                self.custom_minutes.setValue(max(1, min(MAX_TIMER_MINUTES, minutes or 30)))
                self.custom_minutes.show()
            self.master_slider.setValue(int(self._draft.master))
            self.master_spin.setValue(int(self._draft.master))
        finally:
            self._updating = False
        self._rebuild_layer_cards()
        self._rebuild_add_combo()
        self._rebuild_preset_chips_for_category()
        self._refresh_library()
        self._refresh_all_status()

    def _rebuild_layer_cards(self) -> None:
        while self.layer_layout.count():
            item = self.layer_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._layer_cards = {}
        for index, layer in enumerate(self._draft.layers):
            source = self._source_for(layer.source)
            card = AmbientLayerCard(layer, source, index)
            card.changed.connect(self._layer_changed)
            card.remove_requested.connect(self._layer_remove_requested)
            card.relink_requested.connect(self._layer_relink_requested)
            card.set_missing(self._layer_missing(layer))
            self.layer_layout.addWidget(card)
            self._layer_cards[layer.uid] = card
        self.layer_layout.addStretch(1)
        self.layers_title.setText(f"声层  {len(self._draft.layers)} / {MAX_LAYERS}")

    def _rebuild_add_combo(self) -> None:
        self.add_combo.blockSignals(True)
        try:
            self.add_combo.clear()
            present = {layer.source for layer in self._draft.layers}
            if len(self._draft.layers) >= MAX_LAYERS:
                self.add_combo.addItem("已满 6 层", "")
                self.add_combo.setEnabled(False)
            else:
                self.add_combo.addItem("＋ 添加声音", "")
                for source in self.store.catalog.sources:
                    if source.id not in present:
                        self.add_combo.addItem(f"{source.name} · {source.kind_label}", source.id)
                for source_id, raw in self.store.imports.items():
                    if source_id not in present:
                        self.add_combo.addItem(f"{raw.get('name') or '我的录音'} · 我的录音", source_id)
                self.add_combo.setEnabled(self.add_combo.count() > 1)
            self.add_combo.setCurrentIndex(0)
        finally:
            self.add_combo.blockSignals(False)
        style_combo_popup(self.add_combo)

    def _refresh_library(self) -> None:
        query = self.search_edit.text().strip().casefold()
        mode = self._filter_mode
        items: list[tuple] = []
        if mode == 0 and not query:
            for category in self.store.catalog.categories:
                items.append(("cat:" + str(category.index), category.name, "", category.rect))
            self.library_count_label.setText("9 个主题 · 36 套预设")
            self.empty_label.hide()
            self.grid_host.show()
        else:
            pool = list(self.store.catalog.presets) + list(self.store.user_mixes.values())
            if mode == 1:
                pool = [mix for mix in pool if mix.id in self.store.favorites]
            elif mode == 2:
                pool = [mix for mix in self.store.user_mixes.values()]
            if query:
                def matched(mix: AmbientMix) -> bool:
                    names = [mix.name.casefold(), self.store.catalog.categories[mix.art].name.casefold()]
                    names += [self._source_for(layer.source).name.casefold() for layer in mix.layers]
                    return any(query in text for text in names)

                pool = [mix for mix in pool if matched(mix)]
            # Preserve favourite recipes first, then user order and catalog order.
            for mix in pool:
                category = self.store.catalog.categories[mix.art]
                tag = "我的搭配" if mix.id in self.store.user_mixes else "内置预设"
                if mix.id in self.store.favorites:
                    tag += " · 收藏"
                items.append(("mix:" + mix.id, mix.name, tag, category.rect))
            self.library_count_label.setText(f"找到 {len(items)} 套")
            if not items:
                self.grid_host.hide()
                self.empty_label.setText("这里还没有搭配。\n可以先用底部“另存搭配”收下此刻的声音。")
                self.empty_label.show()
            else:
                self.empty_label.hide()
                self.grid_host.show()
        selected = "cat:" + str(self._selected_category) if mode == 0 and not query else "mix:" + self._draft_base_or_effective_id()
        if mode == 0 and not query and self._draft.layers:
            # The category tile mirrors the draft's scene, even after saving a custom mix.
            self._selected_category = max(0, min(8, self._draft.art))
            selected = "cat:" + str(self._selected_category)
        self._populate_grid(items, selected)
        self._refresh_preset_chips()
        self._refresh_saved_combo()

    def _draft_base_or_effective_id(self) -> str:
        return self._base_id or self._draft.id

    def _populate_grid(self, items: list[tuple], selected_id: str) -> None:
        ids = [item[0] for item in items]
        if ids != getattr(self, "_grid_item_ids", []):
            while self.grid_layout.count():
                child = self.grid_layout.takeAt(0)
                if child.widget() is not None:
                    child.widget().deleteLater()
            self._tiles = []
            for index, (item_id, name, subtitle, rect) in enumerate(items):
                tile = SceneTileButton(item_id, name, subtitle, rect)
                tile.clicked.connect(lambda _checked=False, value=item_id: self._tile_clicked(value))
                self.grid_layout.addWidget(tile, index // 3, index % 3)
                self._tiles.append(tile)
            # Keep empty rows from collapsing original aspect ratio.
            for row in range(3):
                self.grid_layout.setRowStretch(row, 1 if row * 3 < len(items) else 0)
            self._grid_item_ids = ids
            self._grid_items = items
        else:
            for index, item in enumerate(items):
                if index >= len(self._tiles):
                    break
                tile = self._tiles[index]
                if tile.subtitle != item[2]:
                    tile.subtitle = item[2]
        for tile in self._tiles:
            tile.set_selected(tile.item_id == selected_id)
            tile.update()

    def _refresh_preset_chips(self) -> None:
        presets = [mix for mix in self.store.catalog.presets if mix.art == self._selected_category]
        if len(self.preset_buttons) != len(presets):
            # A category always owns four chips; never disturb keyboard focus on
            # a tile while only the selected recipe changes.
            return
        for button, preset in zip(self.preset_buttons, presets):
            button.setText(preset.name)
            button.setProperty("presetId", preset.id)
            selected = self._origin == "builtin" and self._base_id == preset.id
            button.setChecked(selected)

    def _on_category_changed_rebuild_chips(self, category_index: int) -> None:
        # Replace chips only when the displayed category actually changes.
        presets = [mix for mix in self.store.catalog.presets if mix.art == category_index]
        while self.preset_row.count():
            item = self.preset_row.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.preset_buttons = []
        name = self.store.catalog.categories[category_index].name
        self.preset_heading.setText(f"{name} · 预设")
        for preset in presets:
            button = QPushButton(preset.name)
            button.setObjectName("AmbientPresetChip")
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.TabFocus)
            button.setToolTip(f"载入内置预设：{preset.name}")
            button.clicked.connect(lambda _checked=False, value=preset.id: self._load_builtin_mix(value))
            self.preset_row.addWidget(button)
            self.preset_buttons.append(button)
        self._refresh_preset_chips()

    def _refresh_saved_combo(self) -> None:
        self.saved_combo.blockSignals(True)
        try:
            self.saved_combo.clear()
            users = list(self.store.user_mixes.values())
            self.saved_combo.addItem(f"我的搭配 · {len(users)}", "")
            for mix in users:
                self.saved_combo.addItem(mix.name, mix.id)
            if self._origin == "user" and self._base_id in self.store.user_mixes:
                idx = self.saved_combo.findData(self._base_id)
                if idx >= 0:
                    self.saved_combo.setCurrentIndex(idx)
        finally:
            self.saved_combo.blockSignals(False)
        style_combo_popup(self.saved_combo)

    def _refresh_hero(self) -> None:
        category = self.store.catalog.categories[max(0, min(8, self._draft.art))]
        suffix = ""
        dirty = self._dirty()
        if self._origin == "new":
            suffix = " · 未保存"
        elif self._origin == "builtin" and dirty:
            suffix = " · 自选"
        elif self._origin == "user" and dirty:
            suffix = " · 已修改"
        elif self._origin == "applied" and dirty:
            suffix = " · 未应用"
        subtitle = f"{category.name} · 总量 {int(self._draft.master)}%"
        self.hero.set_content(category.rect, self._draft.name + suffix, subtitle)
        self.favorite_button.blockSignals(True)
        try:
            can_favorite = bool(self._base_id and (self._base_id in self.store.builtin_mixes or self._base_id in self.store.user_mixes))
            self.favorite_button.setEnabled(can_favorite)
            favorite = can_favorite and self._base_id in self.store.favorites
            self.favorite_button.setChecked(favorite)
            self.favorite_button.setText("♥ 已收藏" if favorite else "♡ 收藏")
        finally:
            self.favorite_button.blockSignals(False)

    def _refresh_all_status(self) -> None:
        self._refresh_hero()
        self._refresh_action_states()
        self._refresh_transport_ui()
        self.card_changed.emit()

    def _refresh_action_states(self) -> None:
        dirty = self._dirty()
        valid = bool(self._draft.layers)
        self.state_badge.blockSignals(True)
        if self._preview_active:
            self.state_badge.setText("试听中")
            self.state_badge.setProperty("state", "preview")
        elif dirty:
            self.state_badge.setText("未应用")
            self.state_badge.setProperty("state", "dirty")
        else:
            self.state_badge.setText("已应用")
            self.state_badge.setProperty("state", "clean")
        _repolish(self.state_badge)
        self.state_badge.blockSignals(False)
        self.apply_button.setEnabled(bool(dirty and valid))
        self.restore_button.setEnabled(bool((dirty or self._preview_active)))
        self.save_button.setEnabled(valid)
        self.preview_button.setEnabled(bool(valid or self._preview_active))
        self.preview_button.setText("■ 停止试听" if self._preview_active else "▶ 试听")
        self.preview_button.setProperty("preview", "true" if self._preview_active else "false")
        _repolish(self.preview_button)
        self.layers_title.setText(f"声层  {len(self._draft.layers)} / {MAX_LAYERS}")

    def _refresh_transport_ui(self) -> None:
        preview = self._preview_active
        applied_ready = self._applied_enabled and bool(self._applied.layers)
        if preview:
            self.transport_button.setText("试听草稿中")
            self.transport_button.setEnabled(False)
        elif not applied_ready:
            self.transport_button.setText("环境声未启用")
            self.transport_button.setEnabled(False)
        elif self._applied_follow:
            if self._session_running:
                self.transport_button.setText("跟随音乐中")
                self.transport_button.setEnabled(False)
                self.transport_button.setToolTip("已应用：音乐播放时环境声淡入，暂停时淡出")
            else:
                self.transport_button.setText("▶ 重新开始环境声")
                self.transport_button.setEnabled(True)
                self.transport_button.setToolTip("定时结束后环境声已停止；点击重新开始，不会开始播放音乐")
        else:
            if self._session_running:
                self.transport_button.setText("■ 停止独立播放")
                self.transport_button.setEnabled(True)
                self.transport_button.setToolTip("只停止环境声，不影响音乐")
            else:
                self.transport_button.setText("▶ 开始独立播放")
                self.transport_button.setEnabled(True)
                self.transport_button.setToolTip("在没有歌曲或音乐暂停时，只播放环境声")
        self.compare_button.setEnabled(bool(applied_ready and not preview))
        if not (applied_ready and not preview) and self.compare_button.isChecked():
            self.compare_button.blockSignals(True)
            self.compare_button.setChecked(False)
            self.compare_button.blockSignals(False)
            self.audio.set_suppressed(False)
        self.compare_button.setToolTip(
            "暂时只保留音乐用于 A/B 对比；不写入应用值" if self.compare_button.isEnabled()
            else "启用并应用环境声、且不在试听时可用"
        )

    # ------------------------------------------------------------ draft edits
    def _draft_edited(self) -> None:
        if self._updating:
            return
        if self._preview_active:
            self._emit_output()
        self._refresh_all_status()

    def _master_slider_changed(self, value: int) -> None:
        self._draft.master = int(value)
        if self.master_spin.value() != value:
            self._updating = True
            try:
                self.master_spin.setValue(int(value))
            finally:
                self._updating = False
        self._draft_edited()

    def _master_spin_changed(self, value: int) -> None:
        self._draft.master = int(value)
        if self.master_slider.value() != value:
            self._updating = True
            try:
                self.master_slider.setValue(int(value))
            finally:
                self._updating = False
        self._draft_edited()

    def _enable_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self._draft_enabled = bool(checked)
        self._draft_edited()

    def _follow_changed(self, _index: int) -> None:
        if self._updating:
            return
        self._draft_follow = bool(self.follow_combo.currentData())
        self._draft_edited()

    def _timer_changed(self, _index: int) -> None:
        if self._updating:
            return
        value = self.timer_combo.currentData()
        if value == -1:
            self.custom_minutes.show()
            self._draft_timer_minutes = int(self.custom_minutes.value())
        else:
            self.custom_minutes.hide()
            self._draft_timer_minutes = int(value or 0)
        if self._preview_active:
            self._timer_schedule_reset()
        self._draft_edited()

    def _custom_timer_changed(self, value: int) -> None:
        if self._updating:
            return
        if self.timer_combo.currentData() == -1:
            self._draft_timer_minutes = int(value)
            if self._preview_active:
                self._timer_schedule_reset()
            self._draft_edited()

    def _timer_schedule_reset(self) -> None:
        self._timer_deadline = None
        self._set_timer_gain(1.0)
        self.countdown_label.setText("")
        self._last_countdown_text = ""

    def _layer_changed(self, _uid: str) -> None:
        if self._preview_active:
            self._emit_output()
        self._refresh_all_status()
        self._refresh_missing_in_cards()

    def _add_source_activated(self, index: int) -> None:
        source_id = self.add_combo.itemData(index)
        if not source_id:
            return
        if len(self._draft.layers) >= MAX_LAYERS:
            self.add_combo.setCurrentIndex(0)
            return
        layer = AmbientLayer(source=str(source_id), level=DEFAULT_LEVEL)
        source = self.store.sources.get(layer.source)
        if source is not None and source.is_event:
            layer.interval_min_s, layer.interval_max_s = source.interval_min_s, source.interval_max_s
        self._draft.layers.append(layer)
        self._rebuild_layer_cards()
        self._rebuild_add_combo()
        self._draft_edited()
        card = self._layer_cards.get(layer.uid)
        if card is not None:
            card.setFocus(Qt.OtherFocusReason)

    def _layer_remove_requested(self, uid: str) -> None:
        self._draft.layers = [layer for layer in self._draft.layers if layer.uid != uid]
        self._rebuild_layer_cards()
        self._rebuild_add_combo()
        self._draft_edited()
        self.add_combo.setFocus(Qt.OtherFocusReason)

    def add_recording(self, path: str | Path, name: str | None = None) -> AmbientLayer | None:
        """Import/reuse a validated recording and append it as one draft layer."""

        if len(self._draft.layers) >= MAX_LAYERS:
            self._set_status("声层已满 6 层；请先移除一层或保存后再导入")
            return None
        source = self.store.import_recording(Path(path), name)
        layer = AmbientLayer(source=source.id, level=DEFAULT_LEVEL, mode="loop", uid="layer-" + uuid.uuid4().hex[:12])
        self._draft.layers.append(layer)
        self._runtime_missing.discard(source.id)
        self._rebuild_layer_cards()
        self._rebuild_add_combo()
        self._draft_edited()
        return layer

    def _import_recording_asked(self) -> None:
        paths, _selected = QFileDialog.getOpenFileNames(
            self,
            "导入环境声录音",
            str(Path.home()),
            "环境声录音 (*.wav *.flac *.ogg);;WAV (*.wav);;FLAC (*.flac);;OGG (*.ogg)",
        )
        if not paths:
            return
        imported_count = 0
        last_error = ""
        for path in paths:
            try:
                layer = self.add_recording(path, Path(path).stem)
                if layer is not None:
                    imported_count += 1
                else:
                    break
            except (AmbientError, OSError) as exc:
                last_error = str(exc)
        if imported_count:
            self._set_status(f"已导入 {imported_count} 条录音并加入当前草稿")
        elif last_error:
            AppMessageBox.warning(self, "无法导入录音", last_error)
            self._set_status("录音导入失败：" + last_error)

    def _layer_relink_requested(self, uid: str) -> None:
        layer = next((item for item in self._draft.layers if item.uid == uid), None)
        if layer is None:
            return
        source = self._source_for(layer.source)
        path, _selected = QFileDialog.getOpenFileName(
            self,
            f"为“{source.name}”重新选择录音",
            str(Path.home()),
            "环境声录音 (*.wav *.flac *.ogg);;所有文件 (*)",
        )
        if not path:
            return
        try:
            self.store.relink_recording(layer, path)
        except AmbientError as exc:
            AppMessageBox.warning(self, "无法定位素材", str(exc))
            return
        self._runtime_missing.discard(layer.source)
        self.audio.refresh() if self._preview_active else None
        self._rebuild_layer_cards()
        self._rebuild_add_combo()
        self._set_status(f"已把“{source.name}”替换为本地录音")
        self._draft_edited()

    def _refresh_missing_in_cards(self) -> None:
        for layer in self._draft.layers:
            card = self._layer_cards.get(layer.uid)
            if card is not None:
                card.set_missing(self._layer_missing(layer))

    # --------------------------------------------------------- recipe loading
    def _remember_discard(self) -> None:
        if self._dirty():
            self._discarded_undo = {
                "draft": self._draft.clone(),
                "origin": self._origin,
                "base_id": self._base_id,
                "base_is_builtin": self._base_is_builtin,
                "enabled": self._draft_enabled,
                "follow": self._draft_follow,
                "timer": self._draft_timer_minutes,
                "category": self._selected_category,
            }
            self.undo_bar.show()
        else:
            self._discarded_undo = None
            self.undo_bar.hide()

    def _set_draft_from_mix(self, mix: AmbientMix, *, origin: str, base_id: str, base_is_builtin: bool) -> None:
        self._draft = self._materialize_defaults(mix.clone())
        self._origin = origin
        self._base_id = base_id
        self._base_is_builtin = base_is_builtin
        self._selected_category = max(0, min(8, self._draft.art))
        self._load_draft_to_controls()
        if self._preview_active:
            self._timer_deadline = None
            self._emit_output()
        self._refresh_all_status()

    def _load_builtin_mix(self, mix_id: str) -> None:
        preset = self.store.builtin_mixes.get(mix_id)
        if preset is None:
            return
        candidate = self._materialize_defaults(preset.clone())
        if not (_mix_content_key(candidate) == _mix_content_key(self._draft) and self._origin == "builtin" and self._base_id == preset.id):
            self._remember_discard()
        self._set_draft_from_mix(candidate, origin="builtin", base_id=preset.id, base_is_builtin=True)
        self._set_status(f"已载入内置搭配：{preset.name}")

    def _rebuild_preset_chips_for_category(self) -> None:
        # Rebuild only if category differs from the chips currently shown.
        current = getattr(self, "_chips_category", None)
        if current != self._selected_category:
            self._on_category_changed_rebuild_chips(self._selected_category)
            self._chips_category = self._selected_category
        else:
            self._refresh_preset_chips()

    def _load_user_mix(self, mix_id: str) -> None:
        mix = self.store.user_mixes.get(mix_id)
        if mix is None:
            return
        candidate = self._materialize_defaults(mix.clone())
        if not (_mix_content_key(candidate) == _mix_content_key(self._draft) and self._origin == "user" and self._base_id == mix.id):
            self._remember_discard()
        self._set_draft_from_mix(candidate, origin="user", base_id=mix.id, base_is_builtin=False)
        self._set_status(f"已打开我的搭配：{mix.name}")

    def _saved_combo_activated(self, index: int) -> None:
        mix_id = self.saved_combo.itemData(index)
        if not mix_id:
            return
        self._load_user_mix(str(mix_id))

    def _tile_clicked(self, item_id: str) -> None:
        if item_id.startswith("cat:"):
            try:
                category = int(item_id.split(":", 1)[1])
            except ValueError:
                return
            first = next((mix for mix in self.store.catalog.presets if mix.art == category), None)
            if first is None:
                return
            self._selected_category = category
            self._rebuild_preset_chips_for_category()
            if self._draft.art != category or self._origin not in {"builtin", "applied"}:
                self._load_builtin_mix(first.id)
            else:
                self._refresh_library()
            return
        if item_id.startswith("mix:"):
            mix_id = item_id.split(":", 1)[1]
            if mix_id in self.store.user_mixes:
                self._load_user_mix(mix_id)
            elif mix_id in self.store.builtin_mixes:
                self._load_builtin_mix(mix_id)

    def _set_filter(self, index: int) -> None:
        self._filter_mode = int(index)
        self._refresh_library()

    def _search_changed(self, _text: str) -> None:
        self._refresh_library()

    def _undo_discarded(self) -> None:
        state = self._discarded_undo
        if state is None:
            return
        self._discarded_undo = None
        self.undo_bar.hide()
        self._draft = state["draft"].clone()
        self._origin = state["origin"]
        self._base_id = state["base_id"]
        self._base_is_builtin = state["base_is_builtin"]
        self._draft_enabled = state["enabled"]
        self._draft_follow = state["follow"]
        self._draft_timer_minutes = state["timer"]
        self._selected_category = state["category"]
        self._load_draft_to_controls()
        if self._preview_active:
            self._emit_output()
        self._refresh_all_status()
        self._set_status("已撤销预设切换，恢复刚才的未保存编辑")

    def _dismiss_undo(self) -> None:
        self._discarded_undo = None
        self.undo_bar.hide()

    # ------------------------------------------------------------- management
    def _show_manage_menu(self) -> None:
        menu = QMenu(self)
        actions = [
            ("新建空白搭配", self._new_draft),
            ("复制当前搭配", self._duplicate_current),
            ("重命名我的搭配…", self._rename_current),
            ("删除我的搭配…", self._delete_current),
            (None, None),
            ("导入搭配包…", self._import_mix_asked),
            ("导出当前搭配…", self._export_mix_asked),
        ]
        for text, slot in actions:
            if text is None:
                menu.addSeparator()
                continue
            action = QAction(text, menu)
            action.triggered.connect(slot)
            menu.addAction(action)
        menu.exec(self.manage_button.mapToGlobal(self.manage_button.rect().bottomLeft()))

    def _new_draft(self) -> None:
        self._remember_discard()
        mix = AmbientMix(
            id="draft-new", name="我的新搭配", art=self._selected_category,
            master=18, layers=[], builtin=False,
        )
        self._set_draft_from_mix(mix, origin="new", base_id="", base_is_builtin=False)
        self._set_status("已新建空白搭配：请从右侧“添加声音”开始")
        self.add_combo.setFocus(Qt.OtherFocusReason)

    def _duplicate_current(self) -> None:
        if not self._draft.layers:
            self._set_status("至少需要一个声层才能复制")
            return
        name = self.store.unique_name(self._draft.name + " 副本")
        try:
            saved = self.store.save_user_mix(self._draft, name)
        except AmbientError as exc:
            AppMessageBox.warning(self, "无法复制搭配", str(exc))
            return
        self._remember_discard()
        self._set_draft_from_mix(saved, origin="user", base_id=saved.id, base_is_builtin=False)
        self._set_status(f"已复制为：{saved.name}")

    def _rename_current(self) -> None:
        if self._origin != "user" or self._base_id not in self.store.user_mixes:
            self._set_status("内置预设是只读的；请先用“另存搭配”保存为自己的搭配")
            return
        current = self.store.user_mixes[self._base_id]
        name, accepted = ask_text(self, "重命名搭配", "新的搭配名称（最多 40 字）", current.name)
        if not accepted:
            return
        try:
            renamed = self.store.rename_user_mix(self._base_id, name)
        except AmbientNameConflict:
            AppMessageBox.warning(self, "名称已被使用", "已经有一个同名搭配，请换一个名称。")
            return
        except AmbientError as exc:
            AppMessageBox.warning(self, "无法重命名", str(exc))
            return
        self._draft.name = renamed.name
        if self._applied.name == current.name:
            self._applied.name = renamed.name
        self._refresh_library()
        self._refresh_all_status()
        self._set_status(f"已重命名为：{renamed.name}")

    def _delete_current(self) -> None:
        if self._origin != "user" or self._base_id not in self.store.user_mixes:
            self._set_status("只能删除“我的搭配”里已保存的搭配")
            return
        mix = self.store.user_mixes[self._base_id]
        answer = AppMessageBox.question(
            self,
            "删除我的搭配",
            f"删除“{mix.name}”？\n原录音和当前正在使用的声音不会被删除。",
            AppMessageBox.Yes | AppMessageBox.No,
            AppMessageBox.No,
        )
        if answer != AppMessageBox.Yes:
            return
        deleted_id = self._base_id
        self.store.delete_user_mix(deleted_id)
        self._origin, self._base_id, self._base_is_builtin = "applied", "", False
        if self._applied_base_id == deleted_id:
            self._applied_origin, self._applied_base_id, self._applied_base_is_builtin = "applied", "", False
        self._applied.name = mix.name
        self._refresh_library()
        self._refresh_all_status()
        self._set_status(f"已删除搭配：{mix.name}（录音仍保留）")

    def _export_mix_asked(self) -> None:
        if not self._draft.layers:
            self._set_status("至少需要一个声层才能导出")
            return
        default_name = (self._draft.name or "环境声搭配").replace("/", "_").replace("\\", "_") + ".merodita-ambient.zip"
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出环境声搭配", str(Path.home() / default_name),
            "Merodita 环境声搭配 (*.merodita-ambient.zip *.zip)",
        )
        if not path:
            return
        include_recordings = any(layer.source not in self.store.builtin_sources for layer in self._draft.layers)
        if include_recordings:
            answer = AppMessageBox.question(
                self, "导出搭配包", "是否将自定义录音一并打包？",
                AppMessageBox.Yes | AppMessageBox.No | AppMessageBox.Cancel,
                AppMessageBox.Yes,
            )
            if answer == AppMessageBox.Cancel:
                return
            include_recordings = answer == AppMessageBox.Yes
        try:
            # Export the current draft even if it is unsaved or differs from
            # the stored recipe.  The transient registry entry never persists.
            temp_id = "mix-" + uuid.uuid4().hex[:12]
            transient = self._draft.clone()
            transient.id = temp_id
            transient.builtin = False
            self.store.user_mixes[temp_id] = transient
            try:
                self.store.export_mix(temp_id, path, include_recordings=include_recordings)
            finally:
                self.store.user_mixes.pop(temp_id, None)
        except (AmbientError, OSError) as exc:
            AppMessageBox.warning(self, "无法导出搭配", str(exc))
            return
        self._set_status("已导出搭配和自定义录音" if include_recordings else "已导出声音搭配")

    def _import_mix_asked(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self, "导入环境声搭配包", str(Path.home()),
            "Merodita 环境声搭配 (*.zip *.merodita-ambient.zip);;所有文件 (*)",
        )
        if not path:
            return
        self.import_mix_archive(path)

    def import_mix_archive(self, path: str | Path, *, conflict: str | None = None) -> bool:
        try:
            if conflict is None:
                try:
                    imported = self.store.import_mix_archive(path, conflict="reject")
                except AmbientNameConflict as exc:
                    if exc.readonly:
                        answer = AppMessageBox.question(
                            self, "名称属于内置预设",
                            f"“{exc.name}”是只读的内置预设名称，不能覆盖。\n\n是否自动改名后导入？",
                            AppMessageBox.Yes | AppMessageBox.No,
                            AppMessageBox.Yes,
                        )
                        if answer != AppMessageBox.Yes:
                            return False
                        imported = self.store.import_mix_archive(path, conflict="rename")
                        return self._finish_imported(imported)
                    answer = AppMessageBox.question(
                        self, "已有同名搭配",
                        f"已经存在“{exc.name}”。\n\n是：覆盖已有搭配；否：自动改名后导入；取消：不导入。",
                        AppMessageBox.Yes | AppMessageBox.No | AppMessageBox.Cancel,
                        AppMessageBox.No,
                    )
                    if answer == AppMessageBox.Yes:
                        imported = self.store.import_mix_archive(path, conflict="overwrite")
                    elif answer == AppMessageBox.No:
                        imported = self.store.import_mix_archive(path, conflict="rename")
                    else:
                        return False
            else:
                imported = self.store.import_mix_archive(path, conflict=conflict)
        except AmbientError as exc:
            AppMessageBox.warning(self, "无法导入搭配", str(exc))
            return False
        return self._finish_imported(imported)

    def _finish_imported(self, imported: list[AmbientMix]) -> bool:
        if not imported:
            return False
        self._remember_discard()
        self._set_draft_from_mix(imported[0], origin="user", base_id=imported[0].id, base_is_builtin=False)
        self._runtime_missing.clear()
        self._set_status(f"已导入搭配：{imported[0].name}")
        return True

    # -------------------------------------------------------------- save/apply
    def save_mix(self, name: str, *, overwrite_id: str | None = None) -> AmbientMix | None:
        if not self._draft.layers:
            self._set_status("至少添加一个声层后才能保存")
            return None
        try:
            saved = self.store.save_user_mix(self._draft, name, overwrite_id=overwrite_id)
        except AmbientNameConflict:
            raise
        except AmbientError as exc:
            AppMessageBox.warning(self, "无法保存搭配", str(exc))
            return None
        self._origin = "user"
        self._base_id = saved.id
        self._base_is_builtin = False
        self._draft.id = saved.id
        self._draft.builtin = False
        self._draft.name = saved.name
        self._refresh_library()
        self._refresh_all_status()
        self._set_status(f"已保存我的搭配：{saved.name}")
        return saved

    def _save_asked(self) -> None:
        initial = self._draft.name
        while True:
            name, accepted = ask_text(self, "另存搭配", "给这套环境声起个名字（最多 40 字）", initial)
            if not accepted:
                return
            try:
                saved = self.save_mix(name)
            except AmbientNameConflict as exc:
                if exc.readonly:
                    AppMessageBox.information(
                        self, "名称属于内置预设",
                        f"“{exc.name}”是只读的内置预设名称，请换一个名字保存。",
                    )
                    initial = exc.name + " 副本"
                    continue
                answer = AppMessageBox.question(
                    self, "搭配名称重复",
                    f"已经有一套名为“{exc.name}”的搭配。\n\n是：覆盖原有搭配；否：重新填写名称；取消：不保存。",
                    AppMessageBox.Yes | AppMessageBox.No | AppMessageBox.Cancel,
                    AppMessageBox.No,
                )
                if answer == AppMessageBox.Yes:
                    try:
                        self.save_mix(exc.name, overwrite_id=exc.mix_id)
                    except AmbientError as error:
                        AppMessageBox.warning(self, "无法覆盖搭配", str(error))
                    return
                if answer == AppMessageBox.No:
                    initial = exc.name
                    continue
                return
            if saved is not None:
                return

    def _apply_clicked(self) -> None:
        self.apply_draft()

    def apply_draft(self) -> bool:
        if not self._draft.layers:
            self._set_status("至少添加一个声层后才能应用")
            return False
        was_preview = self._preview_active
        self._preview_active = False
        try:
            stored = self.store.apply(
                self._draft,
                enabled=bool(self._draft_enabled),
                follow_music=bool(self._draft_follow),
                timer_minutes=int(self._draft_timer_minutes),
            )
        except AmbientError as exc:
            self._preview_active = was_preview
            AppMessageBox.warning(self, "无法应用环境声", str(exc))
            return False
        self._applied = self._materialize_defaults(stored)
        self._draft = self._applied.clone()
        self._applied_enabled = bool(self.store.enabled)
        self._draft_enabled = self._applied_enabled
        self._applied_follow = bool(self.store.follow_music)
        self._draft_follow = self._applied_follow
        self._applied_timer_minutes = int(self.store.timer_minutes)
        self._draft_timer_minutes = self._applied_timer_minutes
        self._applied_origin = self._origin
        self._applied_base_id = self._base_id
        self._applied_base_is_builtin = self._base_is_builtin
        self._session_running = bool(self._applied_enabled)
        self._timer_deadline = None
        self._set_timer_gain(1.0)
        self.undo_bar.hide()
        self._discarded_undo = None
        self._load_draft_to_controls()
        self._emit_output()
        if self._applied_enabled:
            self._set_status("已应用并保存：跟随音乐" if self._applied_follow else "已应用并保存：独立播放")
        else:
            self._set_status("已应用并保存：环境声关闭")
        return True

    def _restore_clicked(self) -> None:
        self.restore_applied()

    def restore_applied(self) -> None:
        if self._preview_active:
            self._preview_active = False
            self._timer_deadline = None
            self._set_timer_gain(1.0)
        self._draft = self._applied.clone()
        self._draft_enabled = self._applied_enabled
        self._draft_follow = self._applied_follow
        self._draft_timer_minutes = self._applied_timer_minutes
        self._origin = self._applied_origin
        self._base_id = self._applied_base_id
        self._base_is_builtin = self._applied_base_is_builtin
        self.undo_bar.hide()
        self._discarded_undo = None
        self._selected_category = self._draft.art
        self._load_draft_to_controls()
        self._emit_output()
        self._set_status("已还原为当前生效的环境声")
        self._refresh_all_status()

    def _favorite_clicked(self, checked: bool) -> None:
        if not self._base_id:
            return
        try:
            self.store.toggle_favorite(self._base_id)
        except AmbientError as exc:
            self._set_status(str(exc))
        self._refresh_library()
        self._refresh_all_status()

    # ------------------------------------------------------------ transport UI
    def _toggle_preview(self) -> None:
        if self._preview_active:
            self.stop_preview()
            self._set_status("已停止试听，回到当前生效的环境声")
        else:
            self.start_preview()

    def start_preview(self) -> bool:
        if not self._draft.layers:
            self._set_status("请先添加至少一个声层再试听")
            return False
        self._preview_active = True
        self._timer_deadline = None
        self._set_timer_gain(1.0)
        self.compare_button.setChecked(False)
        self.audio.set_suppressed(False)
        self._emit_output()
        self._refresh_all_status()
        missing = self._current_missing()
        self._set_status("正在准备试听…" if not missing else "正在试听；部分声源素材缺失")
        return True

    def stop_preview(self) -> None:
        if not self._preview_active:
            return
        self._preview_active = False
        self._timer_deadline = None
        self._set_timer_gain(1.0)
        self.countdown_label.setText("")
        self._last_countdown_text = ""
        self._emit_output()
        self._refresh_all_status()

    def _transport_clicked(self) -> None:
        if self._preview_active or not self._applied_enabled:
            return
        if self._applied_follow and self._session_running:
            return
        if self._session_running:
            self._session_running = False
            self._timer_deadline = None
            self._set_timer_gain(1.0)
            self._emit_output()
            self._refresh_all_status()
            self._set_status("已停止独立播放；音乐不受影响")
        else:
            self._start_session()

    def _start_session(self) -> None:
        self._session_running = True
        self._timer_deadline = None
        self.countdown_label.setText("")
        self._last_countdown_text = ""
        self._set_timer_gain(1.0)
        self._emit_output()
        self._refresh_all_status()
        if self._applied_follow:
            self._set_status("环境声已重新开始：会随音乐播放渐入")
        else:
            self._set_status("独立播放已开始：只播放环境声，音乐由主播放键控制")

    def _compare_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.audio.set_suppressed(bool(checked))
        if checked:
            self._set_status("环境声暂静：正在纯音乐对比，不写入设置")
        elif self._applied_enabled and self._session_running:
            self._set_status("环境声已恢复")

    def _escape_pressed(self) -> None:
        if self._preview_active:
            self.stop_preview()
            self._set_status("Esc：已停止试听并回到当前生效值")
        else:
            self.back_requested.emit()

    def playback_request(self) -> tuple[AmbientMix | None, bool, bool]:
        """Return (mix, follow-music, open/start shared output stream)."""

        if self._preview_active:
            return self._materialize_defaults(self._draft.clone()), False, True
        if not (self._applied_enabled and self._session_running and self._applied.layers):
            return None, False, False
        return self._materialize_defaults(self._applied.clone()), bool(self._applied_follow), not self._applied_follow

    def _emit_output(self) -> None:
        self.output_changed.emit()

    # ------------------------------------------------------------ timer/monitor
    def _set_timer_gain(self, value: float) -> None:
        value = max(0.0, min(1.0, float(value)))
        if abs(value - self._last_timer_gain) > 1e-5 or value == 1.0:
            self._last_timer_gain = value
            self.audio.set_timer_gain(value)

    def _tick(self) -> None:
        if self._closed:
            return
        snapshot = self.audio.snapshot()
        missing = set(snapshot.get("missing") or [])
        if missing != self._runtime_missing:
            self._runtime_missing = missing
            self._refresh_missing_in_cards()
            self._refresh_all_status()
        minutes = int(self._active_timer_minutes())
        if minutes <= 0:
            if self._timer_deadline is not None or abs(self._last_timer_gain - 1.0) > 1e-4:
                self._timer_deadline = None
                self._set_timer_gain(1.0)
            self._update_countdown(None)
            return
        request_mix, follow, _open = self.playback_request()
        audible_now = bool(
            request_mix is not None and (not follow or bool(self._music_playing_provider()))
        )
        if self._timer_deadline is None:
            if not audible_now:
                self._update_countdown(None)
                return
            self._timer_deadline = time.monotonic() + minutes * 60.0
            self._set_timer_gain(1.0)
        remaining = self._timer_deadline - time.monotonic()
        if remaining <= 0:
            self._finish_timer()
            return
        gain = 1.0 if remaining > 10.0 else remaining / 10.0
        self._set_timer_gain(gain)
        self._update_countdown(remaining)

    def _update_countdown(self, remaining: float | None) -> None:
        if remaining is None:
            text = ""
        else:
            text = format_duration(max(0.0, remaining)) + " 后停止"
        if text != self._last_countdown_text:
            self._last_countdown_text = text
            self.countdown_label.setText(text)

    def _finish_timer(self) -> None:
        # The timer belongs to the whole ambient bus: whether the audible
        # source was a draft preview or the applied session, expiry stops it.
        self._preview_active = False
        self._session_running = False
        self._timer_deadline = None
        self._set_timer_gain(0.0)
        self._update_countdown(None)
        self._emit_output()
        self._refresh_all_status()
        self._set_status("定时结束，只停止了环境声；音乐继续由主播放键控制")

    # ---------------------------------------------------------- external hooks
    def on_enter(self) -> None:
        self._runtime_missing = set(self.audio.snapshot().get("missing") or [])
        self._refresh_missing_in_cards()
        self._refresh_all_status()

    def on_leave(self) -> None:
        if self._preview_active:
            self.stop_preview()
        if self.compare_button.isChecked():
            self._updating = True
            try:
                self.compare_button.setChecked(False)
            finally:
                self._updating = False
            self.audio.set_suppressed(False)
        self._refresh_all_status()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._ticker.stop()
        self._preview_active = False
        self._timer_deadline = None
        self._escape_shortcut.setEnabled(False)

    def has_applied_ambient(self) -> bool:
        return bool(self._applied_enabled)

    def report_audio_error(self, message: str) -> None:
        self._set_status("无法打开音频输出：" + str(message))

    def short_status(self) -> str:
        if self._preview_active:
            return f"试听中 · {self._draft.name}"
        if not self._applied_enabled:
            return "已关闭"
        if self._applied_follow:
            return f"跟随音乐 · {self._applied.name}" if self._session_running else f"跟随音乐已停止 · {self._applied.name}"
        return f"独立播放 · {self._applied.name}" if self._session_running else f"独立播放待开始 · {self._applied.name}"

    def card_status(self) -> tuple[str, bool]:
        if self._preview_active:
            missing = self._current_missing()
            if missing:
                return f"试听中 · 素材缺失（{len(missing)}）", False
            return f"试听中 · {self._draft.name} · 总量 {int(self._draft.master)}%", True
        if not self._applied_enabled:
            return f"关闭 · {self._applied.name} · 总量 {int(self._applied.master)}%", False
        missing = self._current_missing()
        if missing:
            return f"素材缺失（{len(missing)}）· {self._applied.name}", False
        if self._applied_follow:
            if self._session_running:
                return f"跟随音乐 · {self._applied.name} · 总量 {int(self._applied.master)}%", True
            return f"跟随音乐已停止 · {self._applied.name}", False
        if self._session_running:
            return f"独立播放 · {self._applied.name} · 总量 {int(self._applied.master)}%", True
        return f"独立播放 · 待开始 · {self._applied.name}", False

    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setToolTip(message)


__all__ = [
    "AmbientHero",
    "AmbientLayerCard",
    "AmbientPage",
    "SceneTileButton",
    "ambient_atlas",
]
