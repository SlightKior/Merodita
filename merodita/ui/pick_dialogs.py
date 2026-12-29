"""歌曲和耳机的选择对话框。"""

from __future__ import annotations

from PySide6.QtCore import QAbstractListModel, QModelIndex, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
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
from .track_thumbnails import TrackThumbnails
from .widgets import ChartCurve, CurveChart

NONE_ID = -1


class _PickerRows(QAbstractListModel):
    def __init__(
        self,
        view: QListView,
        empty_label: str,
        *,
        none_label: str | None = None,
        photos: bool = False,
    ) -> None:
        super().__init__(view)
        self._rows: list[Track] | list[Headphone] = []
        self._empty_label = empty_label
        self._none_label = none_label
        self._thumbnails = TrackThumbnails(self) if photos else None
        if self._thumbnails is not None:
            self._thumbnails.changed.connect(view.viewport().update)

    def set_rows(self, rows: list[Track] | list[Headphone]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return max(1, len(self._rows) + int(self._none_label is not None))

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not self._rows and self._none_label is None:
            return Qt.ItemFlag.NoItemFlags
        return super().flags(index)

    def index_for_id(self, item_id: int) -> QModelIndex:
        if self._none_label is not None and item_id == NONE_ID:
            return self.index(0)
        offset = int(self._none_label is not None)
        for row, item in enumerate(self._rows, start=offset):
            if item.id == item_id:
                return self.index(row)
        return QModelIndex()

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if self._none_label is not None:
            if row == 0:
                if role == Qt.DisplayRole:
                    return self._none_label
                return NONE_ID if role == Qt.UserRole else None
            row -= 1
        if not self._rows:
            return self._empty_label if role == Qt.DisplayRole else None

        item = self._rows[row]
        if role == Qt.UserRole:
            return item.id
        if isinstance(item, Track):
            if role == Qt.DisplayRole:
                favorite = " ★" if item.favorite else ""
                return (
                    f"{item.title}{favorite}\n{item.artist or '未知艺人'}    "
                    f"{format_timecode(item.duration_ms, compact=True)}"
                )
            if role == Qt.ToolTipRole:
                return f"{item.title}\n{item.artist}\n{item.album}"
        else:
            if role == Qt.DisplayRole:
                return f"{item.name}\n{item.measurement_source or '测量来源未填写'}"
            if role == Qt.ToolTipRole:
                return item.name
            if role == Qt.DecorationRole and self._thumbnails is not None and item.photo is not None:
                image = self._thumbnails.get(item.photo.path)
                if image is not None:
                    return QIcon(QPixmap.fromImage(image))
        return None


def _picker_list(spacing: int) -> QListView:
    view = QListView()
    view.setObjectName("LibraryList")
    view.setSpacing(spacing)
    view.setUniformItemSizes(True)
    view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
    return view


def _selected_id(view: QListView) -> int | None:
    indexes = view.selectedIndexes()
    return indexes[0].data(Qt.UserRole) if indexes else None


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

        self.list = _picker_list(3)
        self._model = _PickerRows(self.list, "没有匹配的歌曲")
        self.list.setModel(self._model)
        self.list.selectionModel().selectionChanged.connect(self._selection_changed)
        self.list.doubleClicked.connect(self._accept_if_selected)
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
            self.list.setCurrentIndex(self._model.index_for_id(current_track_id))

    def _schedule_filter(self, *_args) -> None:
        self._filter_timer.start()

    def _filter(self) -> None:
        tokens = self.search_edit.text().lower().split()
        rows = self._tracks
        if tokens:
            rows = []
            for track in self._tracks:
                haystack = f"{track.title} {track.artist} {track.album}".lower()
                if all(token in haystack for token in tokens):
                    rows.append(track)
        self._model.set_rows(rows)
        self._selection_changed()

    def _selection_changed(self) -> None:
        self._selected_id = _selected_id(self.list)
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
        self._by_id = {headphone.id: headphone for headphone in headphones}
        self._none_label = none_label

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
        self.list = _picker_list(4)
        self.list.setProperty("headphonePicker", True)
        self.list.setIconSize(QSize(42, 42))
        self.list.setMinimumWidth(280)
        self._model = _PickerRows(
            self.list,
            "还没有耳机曲线，请先在素材库导入",
            none_label=none_label if allow_none else None,
            photos=True,
        )
        self.list.setModel(self._model)
        self.list.selectionModel().selectionChanged.connect(self._selection_changed)
        self.list.doubleClicked.connect(self._accept_if_selected)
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
        target_id = NONE_ID if current_id is None and allow_none else current_id
        if target_id is not None:
            self.list.setCurrentIndex(self._model.index_for_id(target_id))

    def _filter(self, *_args) -> None:
        tokens = self.search_edit.text().lower().split()
        selected = self._selected_data()
        rows = self._headphones
        if tokens:
            rows = []
            for headphone in self._headphones:
                haystack = f"{headphone.name} {headphone.measurement_source} {headphone.notes}".lower()
                if all(token in haystack for token in tokens):
                    rows.append(headphone)
        self._model.set_rows(rows)
        if selected is not None:
            self.list.setCurrentIndex(self._model.index_for_id(selected))
        if self._selected_data() is None:
            self._selection_changed()

    def _selected_data(self) -> int | None:
        return _selected_id(self.list)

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
