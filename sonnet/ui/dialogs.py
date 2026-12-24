"""曲线查看等辅助对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..curves import CurveData, correction_curve, load_curve_file
from ..models import Headphone
from .app_dialogs import FramelessDialog, WindowBar
from .theme import COLORS
from .widgets import ChartCurve, CurveChart


class CurveCompareDialog(FramelessDialog):
    def __init__(
        self,
        source: Headphone,
        target: Headphone | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("曲线对比")
        self.setMinimumSize(760, 680)
        self.resize(820, 720)
        self.source = source
        self.target = target

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(12)
        self.window_bar = WindowBar(self, "补偿曲线")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        info = QHBoxLayout()
        self.source_label = QLabel("")
        self.source_label.setObjectName("DialogSourceLabel")
        self.target_label = QLabel("")
        self.target_label.setObjectName("DialogTargetLabel")
        info.addWidget(self.source_label, 1)
        info.addWidget(self.target_label, 1)
        root.addLayout(info)

        frequency_panel = QChartPanel()
        self.frequency_chart = CurveChart()
        self.frequency_chart.setMinimumHeight(250)
        frequency_panel.layout().addWidget(self.frequency_chart)
        root.addWidget(frequency_panel, 1)

        correction_panel = QChartPanel()
        self.correction_chart = CurveChart()
        self.correction_chart.setMinimumHeight(230)
        correction_panel.layout().addWidget(self.correction_chart)
        root.addWidget(correction_panel, 1)

        self.warning_label = QLabel("")
        self.warning_label.setObjectName("DialogWarningLabel")
        self.warning_label.setWordWrap(True)
        root.addWidget(self.warning_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = QPushButton("关闭")
        close.setObjectName("GhostButton")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        root.addLayout(buttons)
        self._populate()

    def _populate(self) -> None:
        self.source_label.setText(f"源耳机：{self.source.name}")
        self.target_label.setText(
            f"目标耳机：{self.target.name}" if self.target else "目标耳机：原声"
        )
        try:
            source_curve = load_curve_file(self.source.curve_path)
            source_normalized = source_curve.normalized(1000.0, require_anchor=False)
        except Exception as exc:
            self.frequency_chart.set_curves([])
            self.correction_chart.set_curves([])
            self.warning_label.setText(f"无法读取源耳机曲线：{exc}")
            return

        curves = [ChartCurve(self.source.name, source_normalized, QColor(COLORS["teal"]))]
        warnings: list[str] = []
        if self.source.measurement_source and self.target and self.target.measurement_source:
            if self.source.measurement_source != self.target.measurement_source:
                warnings.append("两条曲线的测量来源不一致，补偿结果可能不可靠。")

        if self.target is not None:
            try:
                target_curve = load_curve_file(self.target.curve_path)
                target_normalized = target_curve.normalized(1000.0, require_anchor=False)
                curves.append(
                    ChartCurve(
                        self.target.name,
                        target_normalized,
                        QColor(COLORS["text_strong"]),
                    )
                )
                correction = correction_curve(source_curve, target_curve)
                correction_curve_data = CurveData(correction.freq, correction.gain_db)
                self.correction_chart.set_curves(
                    [ChartCurve("补偿", correction_curve_data, QColor(COLORS["text_muted"]))]
                )
                warnings.extend(correction.warnings)
            except Exception as exc:
                self.correction_chart.set_curves([])
                warnings.append(str(exc))
        else:
            self.correction_chart.set_curves([])
        self.frequency_chart.set_curves(curves)
        self.warning_label.setText("\n".join(warnings))


class QChartPanel(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("Panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(0)
        self._layout = layout
