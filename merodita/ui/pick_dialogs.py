"""歌曲和耳机的选择对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..curves import load_curve_file
from ..models import Headphone, Track
from ..timeline import format_timecode
from .app_dialogs import FramelessDialog, WindowBar
from .theme import COLORS
from .widgets import ChartCurve, CurveChart, make_image_qicon

NONE_ID = -1


def _icon_for(path: str | None) -> QIcon:
    if not path:
        return QIcon()
    return make_image_qicon(path, 42, checker=False)


class SongPickerDialog(FramelessDialog):
    def __init__(
        self,
        parent: QWidget | None,
        tracks: list[Track],
        current_track_id: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择歌曲")
        self.setMinimumSize(680, 520)
        self.resize(760, 600)
        self.setModal(True)
        self._tracks = tracks
        self._selected_id: int | None = None
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(140)
        self._filter_timer.timeout.connect(self._filter)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(12)
        self.window_bar = WindowBar(self, "选择歌曲", "从已导入的歌曲库中选择")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索歌曲、歌手、专辑")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._schedule_filter)
        root.addWidget(self.search_edit)

        self.list = QListWidget()
        self.list.setObjectName("LibraryList")
        self.list.setSpacing(3)
        self.list.setUniformItemSizes(True)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(lambda _: self._accept_if_selected())
        root.addWidget(self.list, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("GhostButton")
        cancel.clicked.connect(self.reject)
        self.select_button = QPushButton("播放所选")
        self.select_button.setObjectName("AccentButton")
        self.select_button.setEnabled(False)
        self.select_button.clicked.connect(self._accept_if_selected)
        buttons.addWidget(cancel)
        buttons.addWidget(self.select_button)
        root.addLayout(buttons)

        self._filter()
        if current_track_id is not None:
            for row in range(self.list.count()):
                if self.list.item(row).data(Qt.UserRole) == current_track_id:
                    self.list.setCurrentRow(row)
                    break

    def _schedule_filter(self, *_args) -> None:
        self._filter_timer.start()

    def _filter(self, *_args) -> None:
        query = self.search_edit.text().strip().lower()
        tokens = [token for token in query.split() if token]
        self._selected_id = None
        self.list.blockSignals(True)
        self.list.clear()
        count = 0
        for track in self._tracks:
            haystack = f"{track.title} {track.artist} {track.album}".lower()
            if tokens and not all(token in haystack for token in tokens):
                continue
            favorite = " ★" if track.favorite else ""
            item = QListWidgetItem(
                f"{track.title}{favorite}\n{track.artist or '未知艺人'}    "
                f"{format_timecode(track.duration_ms, compact=True)}"
            )
            item.setData(Qt.UserRole, track.id)
            item.setToolTip(f"{track.title}\n{track.artist}\n{track.album}")
            self.list.addItem(item)
            count += 1
        if count == 0:
            item = QListWidgetItem("没有匹配的歌曲")
            item.setFlags(Qt.NoItemFlags)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.select_button.setEnabled(False)

    def _selection_changed(self) -> None:
        item = self.list.currentItem()
        self._selected_id = (
            int(item.data(Qt.UserRole)) if item is not None and item.data(Qt.UserRole) is not None else None
        )
        self.select_button.setEnabled(self._selected_id is not None)

    def _accept_if_selected(self) -> None:
        if self._selected_id is not None:
            self.accept()

    def selected_track_id(self) -> int | None:
        return self._selected_id


class HeadphonePickerDialog(FramelessDialog):
    def __init__(
        self,
        parent: QWidget | None,
        headphones: list[Headphone],
        *,
        title: str,
        current_id: int | None = None,
        allow_none: bool = False,
        none_label: str = "未选择",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(760, 560)
        self.resize(840, 640)
        self.setModal(True)
        self._headphones = headphones
        self._allow_none = allow_none
        self._none_label = none_label
        self._by_id = {headphone.id: headphone for headphone in headphones}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(12)
        self.window_bar = WindowBar(self, title, "从素材库的耳机曲库中选择")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索耳机名称或测量来源")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filter)
        root.addWidget(self.search_edit)

        splitter = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setObjectName("LibraryList")
        self.list.setSpacing(4)
        self.list.setMinimumWidth(280)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(lambda _: self._accept_if_selected())
        splitter.addWidget(self.list)

        detail = QFrame()
        detail.setObjectName("Panel")
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(16, 16, 16, 16)
        detail_layout.setSpacing(8)
        self.chart = CurveChart()
        self.chart.setMinimumHeight(240)
        detail_layout.addWidget(self.chart, 1)
        self.name_label = QLabel("请选择耳机")
        self.name_label.setObjectName("CurveNameLabel")
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("CurveMetaLabel")
        self.note_label = QLabel("")
        self.note_label.setObjectName("DialogMuted")
        self.note_label.setWordWrap(True)
        detail_layout.addWidget(self.name_label)
        detail_layout.addWidget(self.meta_label)
        detail_layout.addWidget(self.note_label)
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("GhostButton")
        cancel.clicked.connect(self.reject)
        self.select_button = QPushButton("选择")
        self.select_button.setObjectName("AccentButton")
        self.select_button.setEnabled(False)
        self.select_button.clicked.connect(self._accept_if_selected)
        buttons.addWidget(cancel)
        buttons.addWidget(self.select_button)
        root.addLayout(buttons)

        self._filter()
        target_data = (
            current_id
            if current_id is not None
            else (NONE_ID if allow_none else None)
        )
        if target_data is not None:
            for row in range(self.list.count()):
                if self.list.item(row).data(Qt.UserRole) == target_data:
                    self.list.setCurrentRow(row)
                    break
        else:
            self.select_button.setEnabled(False)

    def _filter(self, *_args) -> None:
        query = self.search_edit.text().strip().lower()
        tokens = [token for token in query.split() if token]
        selected = self._selected_data()
        self.list.blockSignals(True)
        self.list.clear()
        if self._allow_none:
            item = QListWidgetItem(self._none_label)
            item.setData(Qt.UserRole, NONE_ID)
            self.list.addItem(item)
        for headphone in self._headphones:
            haystack = f"{headphone.name} {headphone.measurement_source} {headphone.notes}".lower()
            if tokens and not all(token in haystack for token in tokens):
                continue
            item = QListWidgetItem(
                f"{headphone.name}\n{headphone.measurement_source or '测量来源未填写'}"
            )
            item.setData(Qt.UserRole, headphone.id)
            item.setIcon(_icon_for(headphone.photo.path if headphone.photo else None))
            item.setToolTip(headphone.name)
            self.list.addItem(item)
        if self.list.count() == 0:
            item = QListWidgetItem("还没有耳机曲线，请先在素材库导入")
            item.setFlags(Qt.NoItemFlags)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.select_button.setEnabled(False)
        if selected is not None:
            for row in range(self.list.count()):
                if self.list.item(row).data(Qt.UserRole) == selected:
                    self.list.setCurrentRow(row)
                    break

    def _selected_data(self) -> int | None:
        item = self.list.currentItem() if hasattr(self, "list") else None
        if item is None:
            return None
        value = item.data(Qt.UserRole)
        return None if value is None else int(value)

    def _selection_changed(self) -> None:
        value = self._selected_data()
        if value is None or value == NONE_ID:
            self.chart.set_curves([])
            self.name_label.setText(
                self._none_label if self._allow_none else "请选择耳机"
            )
            self.meta_label.setText("")
            self.note_label.setText("")
            self.select_button.setEnabled(self._allow_none and value == NONE_ID)
            return
        headphone = self._by_id.get(value)
        if headphone is None:
            self.select_button.setEnabled(False)
            return
        self.select_button.setEnabled(True)
        self.name_label.setText(headphone.name)
        self.meta_label.setText(
            f"测量来源：{headphone.measurement_source or '未填写'}"
        )
        self.note_label.setText(
            "还没有耳机照片，主界面会显示耳机名称。" if headphone.photo is None else ""
        )
        try:
            curve = load_curve_file(headphone.curve_path)
            normalized = curve.normalized(1000.0, require_anchor=False)
            self.chart.set_curves(
                [ChartCurve(headphone.name, normalized, QColor(COLORS["accent"]))]
            )
        except Exception as exc:  # noqa: BLE001
            self.chart.set_curves([])
            self.note_label.setText(f"无法预览曲线：{exc}")

    def _accept_if_selected(self) -> None:
        if self.select_button.isEnabled():
            self.accept()

    def selected_headphone_id(self) -> int | None:
        value = self._selected_data()
        if value is None or value == NONE_ID:
            return None
        return value
