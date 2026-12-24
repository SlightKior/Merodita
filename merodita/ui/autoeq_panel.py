"""AutoEQ 本地与在线目录面板。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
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

from ..autoeq import AutoEQEntry, AutoEQService
from ..curves import format_frequency, load_curve_file
from ..db import Repository
from ..library import LibraryService
from .app_dialogs import AppMessageBox as QMessageBox
from .theme import COLORS, style_combo_popup
from .widgets import ChartCurve, CurveChart

REQUESTED_BRANDS = [
    "Sennheiser",
    "Beyerdynamic",
    "AKG",
    "Tanchjim",
    "Moondrop",
    "HiFiMan",
    "Sony",
]


class OnlineIndexWorker(QThread):
    index_ready = Signal(object)
    index_failed = Signal(str)

    def __init__(self, service: AutoEQService, parent=None) -> None:
        super().__init__(parent)
        self.service = service

    def run(self) -> None:
        try:
            self.index_ready.emit(self.service.refresh_online_index())
        except Exception as exc:  # noqa: BLE001
            self.index_failed.emit(str(exc))


class AutoEQPanel(QWidget):
    imported = Signal()

    def __init__(
        self,
        service: AutoEQService,
        repository: Repository,
        library: LibraryService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.repository = repository
        self.library = library
        self._entries: list[AutoEQEntry] = []
        self._by_id: dict[str, AutoEQEntry] = {}
        self._selected_id: str | None = None
        self._index_worker: OnlineIndexWorker | None = None
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._filter)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("AutoEQ 头戴式曲线库")
        title.setObjectName("DialogTitle")
        self.info_label = QLabel("")
        self.info_label.setObjectName("DialogMuted")
        title_box.addWidget(title)
        title_box.addWidget(self.info_label)
        header.addLayout(title_box)
        header.addStretch(1)
        root.addLayout(header)

        toolbar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索品牌或型号，例如 HD 650、WH-1000XM5")
        self.search_edit.textChanged.connect(self._schedule_filter)
        toolbar.addWidget(self.search_edit, 1)

        self.brand_combo = QComboBox()
        self.brand_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.brand_combo.setMinimumContentsLength(6)
        self.brand_combo.addItem("全部品牌", "")
        for brand in REQUESTED_BRANDS:
            self.brand_combo.addItem(brand, brand)
        style_combo_popup(self.brand_combo)
        self.brand_combo.currentIndexChanged.connect(self._schedule_filter)
        toolbar.addWidget(self.brand_combo)

        self.include_all = QCheckBox("显示全部 AutoEQ 在线目录")
        self.include_all.setToolTip(
            "关闭时只显示已下载到本地的曲线；打开后会列出 AutoEQ 全部头戴式模型，"
            "没有下载的曲线会在导入时从 GitHub 获取。"
        )
        self.include_all.toggled.connect(self._schedule_filter)
        toolbar.addWidget(self.include_all)
        self.refresh_index_button = QPushButton("联网刷新")
        self.refresh_index_button.setObjectName("GhostButton")
        self.refresh_index_button.setToolTip("从 GitHub 刷新 AutoEQ 头戴式目录")
        self.refresh_index_button.clicked.connect(self._refresh_online_index)
        toolbar.addWidget(self.refresh_index_button)
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Horizontal)
        self.result_list = QListWidget()
        self.result_list.setObjectName("LibraryList")
        self.result_list.setMinimumWidth(320)
        self.result_list.setSpacing(3)
        self.result_list.setUniformItemSizes(True)
        self.result_list.setWordWrap(False)
        self.result_list.setTextElideMode(Qt.ElideMiddle)
        self.result_list.itemSelectionChanged.connect(self._selection_changed)
        self.result_list.itemDoubleClicked.connect(lambda _: self._import_selected())
        splitter.addWidget(self.result_list)

        detail = QFrame()
        detail.setObjectName("Panel")
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(16, 16, 16, 16)
        detail_layout.setSpacing(9)
        self.chart = CurveChart()
        self.chart.setMinimumHeight(260)
        detail_layout.addWidget(self.chart, 1)
        self.name_label = QLabel("请选择一款耳机")
        self.name_label.setObjectName("CurveNameLabel")
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("CurveMetaLabel")
        self.source_label = QLabel("")
        self.source_label.setObjectName("CurveSourceLabel")
        self.status_label = QLabel("")
        self.status_label.setObjectName("CurveNotesLabel")
        self.status_label.setWordWrap(True)
        detail_layout.addWidget(self.name_label)
        detail_layout.addWidget(self.meta_label)
        detail_layout.addWidget(self.source_label)
        detail_layout.addWidget(self.status_label)
        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self.download_button = QPushButton("下载到本地库")
        self.download_button.setObjectName("GhostButton")
        self.download_button.clicked.connect(self._download_selected)
        self.import_button = QPushButton("导入到我的耳机")
        self.import_button.setObjectName("AccentButton")
        self.import_button.clicked.connect(self._import_selected)
        action_row.addWidget(self.download_button)
        action_row.addWidget(self.import_button)
        detail_layout.addLayout(action_row)
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        self.info_label.setText(self._info_text())

    def _schedule_filter(self, *_args) -> None:
        self._filter_timer.start()

    def refresh(self) -> None:
        self._filter_timer.stop()
        self.info_label.setText(self._info_text())
        self._filter()

    def _refresh_online_index(self) -> None:
        if self._index_worker is not None and self._index_worker.isRunning():
            return
        self.refresh_index_button.setEnabled(False)
        self.refresh_index_button.setText("刷新中")
        worker = OnlineIndexWorker(self.service, self)
        worker.index_ready.connect(self._on_index_ready)
        worker.index_failed.connect(self._on_index_failed)
        worker.finished.connect(worker.deleteLater)
        self._index_worker = worker
        worker.start()

    def _on_index_ready(self, _info) -> None:
        self.refresh_index_button.setEnabled(True)
        self.refresh_index_button.setText("联网刷新")
        self._index_worker = None
        self.info_label.setText(self._info_text())
        self._filter()
        self._set_status("AutoEQ 在线目录已刷新")
        if self._selected_id in self._by_id:
            self._show_entry(self._by_id[self._selected_id])

    def _on_index_failed(self, message: str) -> None:
        self.refresh_index_button.setEnabled(True)
        self.refresh_index_button.setText("联网刷新")
        self._index_worker = None
        QMessageBox.warning(self, "联网刷新失败", message)

    def _info_text(self) -> str:
        local_count = len(self.service.local_entries())
        all_count = self.service.info.count
        return f"本地已有 {local_count} 款头戴式曲线，AutoEQ 目录共 {all_count} 款。"

    def _filter(self, *_args) -> None:
        query = self.search_edit.text().strip()
        brand = self.brand_combo.currentData() or ""
        entries = self.service.search(query, brand, include_all=self.include_all.isChecked())
        self._entries = entries
        self._by_id = {entry.id: entry for entry in entries}
        selected_id = self._selected_id
        self.result_list.blockSignals(True)
        self.result_list.clear()
        selected_row = -1
        for row, entry in enumerate(entries):
            status = "已预载" if entry.preloaded else ("已下载" if entry.downloaded else "需下载")
            item = QListWidgetItem(
                f"{entry.model}\n{entry.measurement_label}  {status}"
            )
            item.setData(Qt.UserRole, entry.id)
            item.setToolTip(
                f"{entry.model}\n{entry.source_label} / {entry.rig or '未标注测量架'}\n"
                f"{entry.repo_path}"
            )
            self.result_list.addItem(item)
            if entry.id == selected_id:
                selected_row = row
        self.result_list.blockSignals(False)
        if selected_row >= 0:
            self.result_list.setCurrentRow(selected_row)
        elif entries:
            self.result_list.setCurrentRow(0)
        else:
            self._selected_id = None
            self._show_empty()
            self.name_label.setText("没有匹配的耳机")
            self.meta_label.setText("换一个关键词，或打开“显示全部 AutoEQ 在线目录”。")

    def _selection_changed(self) -> None:
        item = self.result_list.currentItem()
        if item is None:
            self._selected_id = None
            self._show_empty()
            return
        self._selected_id = str(item.data(Qt.UserRole))
        self._show_entry(self._by_id.get(self._selected_id))

    def _show_empty(self) -> None:
        self.chart.set_curves([])
        self.name_label.setText("请选择一款耳机")
        self.meta_label.setText("")
        self.source_label.setText("")
        self.status_label.setText("")
        self.download_button.setVisible(False)
        self.import_button.setVisible(False)
        self.import_button.setEnabled(False)

    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)

    def _show_entry(self, entry: AutoEQEntry | None) -> None:
        if entry is None:
            self._show_empty()
            return
        self.name_label.setText(entry.model)
        local = entry.local
        self.source_label.setText(
            f"测量来源：{entry.measurement_label}  |  分类：{entry.category}"
        )
        if entry.preloaded:
            state = "随程序预载在本地 AutoEQ 库"
        elif entry.downloaded or local:
            state = "已下载到本地 AutoEQ 库"
        else:
            state = "尚未下载，需要联网获取"
        already = self._is_imported(entry)
        if already:
            state += "；已经导入到我的耳机"
        self.status_label.setText(state)
        self.download_button.setVisible(not local)
        self.import_button.setVisible(True)
        self.import_button.setEnabled(local and not already)
        if local and entry.curve_path is not None:
            try:
                curve = load_curve_file(entry.curve_path)
                normalized = curve.normalized(1000.0, require_anchor=False)
                self.meta_label.setText(
                    f"{format_frequency(curve.f_min)} 至 {format_frequency(curve.f_max)}，"
                    f"{len(curve.freq)} 个数据点"
                )
                self.chart.set_curves(
                    [ChartCurve(entry.model, normalized, QColor(COLORS["accent"]))]
                )
                return
            except Exception as exc:  # noqa: BLE001
                self.status_label.setText(f"{state}\n无法预览曲线：{exc}")
        self.meta_label.setText("曲线尚未下载。下载到本地库后可以预览并导入。")
        self.chart.set_curves([])

    def _is_imported(self, entry: AutoEQEntry) -> bool:
        for headphone in self.repository.list_headphones():
            if (
                headphone.name == entry.model
                and headphone.measurement_source == entry.measurement_label
            ):
                return True
        return False

    def _download_selected(self) -> None:
        entry = self._by_id.get(self._selected_id or "")
        if entry is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.service.download(entry)
        except Exception as exc:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "下载失败", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.info_label.setText(self._info_text())
        self._filter()
        self._show_entry(entry)

    def _import_selected(self) -> None:
        entry = self._by_id.get(self._selected_id or "")
        if entry is None or not entry.local or entry.curve_path is None:
            return
        if self._is_imported(entry):
            return
        try:
            self.library.import_curve(
                entry.curve_path,
                name=entry.model,
                measurement_source=entry.measurement_label,
                notes=f"AutoEQ: {entry.repo_path}",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.imported.emit()
        self._show_entry(entry)
