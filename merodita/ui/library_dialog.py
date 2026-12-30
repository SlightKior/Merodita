"""素材库对话框。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .micro_motion import StackTransition
from ..autoeq import AutoEQService
from ..curves import format_frequency, load_curve_file
from ..db import Repository
from ..library import LibraryService
from ..models import Cover, Headphone, Photo
from .app_dialogs import AppMessageBox as QMessageBox
from .app_dialogs import FramelessDialog, WindowBar
from .autoeq_panel import AutoEQPanel
from .theme import COLORS, style_combo_popup
from .widgets import (
    ChartCurve,
    CurveChart,
    ElidedLabel,
    make_image_icon,
    make_image_qicon,
    navigation_icon,
)


def choose_open_files(
    parent: QWidget,
    title: str,
    filters: str,
    settings_key: str,
    settings: QSettings | None = None,
) -> list[str]:
    if settings is None:
        settings = QSettings("Merodita", "CloudAudition")
    start = str(settings.value(f"paths/{settings_key}", str(Path.cwd())))
    files, _ = QFileDialog.getOpenFileNames(parent, title, start, filters)
    if files:
        settings.setValue(f"paths/{settings_key}", str(Path(files[0]).parent))
    return files


STATUS_GREEN = "#45C07A"
STATUS_GRAY = "#7E8A97"


def _display_image_name(name: str, limit: int = 22) -> str:
    if len(name) <= limit:
        return name
    return name[: limit - 1].rstrip() + "…"


class CurveRowWidget(QWidget):
    def __init__(
        self,
        title: str,
        subtitle: str,
        has_photo: bool,
        height: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFixedHeight(height)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(8)
        dot = QFrame()
        dot.setFixedSize(10, 10)
        color = STATUS_GREEN if has_photo else STATUS_GRAY
        dot.setStyleSheet(
            f"background: {color}; border: 1px solid rgba(255,255,255,0.75);"
            " border-radius: 5px;"
        )
        layout.addWidget(dot, 0, Qt.AlignTop)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        title_label = ElidedLabel(title)
        title_label.setObjectName("TrackTitle")
        subtitle_label = ElidedLabel(subtitle)
        subtitle_label.setObjectName("TrackArtist")
        text_layout.addWidget(title_label)
        text_layout.addWidget(subtitle_label)
        layout.addLayout(text_layout, 1)


class HeadphoneEditDialog(FramelessDialog):
    def __init__(self, headphone: Headphone, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑耳机信息")
        self.setMinimumWidth(420)
        self._headphone = headphone
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 20)
        layout.setSpacing(14)
        self.window_bar = WindowBar(self, "编辑耳机信息")
        self.attach_window_bar(self.window_bar)
        layout.addWidget(self.window_bar)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)
        self.name_edit = QLineEdit(headphone.name)
        self.source_edit = QLineEdit(headphone.measurement_source)
        self.source_edit.setPlaceholderText("例如 oratory1990 或 自测数据")
        self.notes_edit = QLineEdit(headphone.notes)
        self.notes_edit.setPlaceholderText("可选")
        form.addRow("名称", self.name_edit)
        form.addRow("测量来源", self.source_edit)
        form.addRow("备注", self.notes_edit)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("GhostButton")
        save = QPushButton("保存")
        save.setObjectName("AccentButton")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def _save(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.information(self, "需要名称", "耳机名称不能为空")
            return
        self.accept()

    def values(self) -> tuple[str, str, str]:
        return (
            self.name_edit.text().strip(),
            self.source_edit.text().strip(),
            self.notes_edit.text().strip(),
        )


class LibraryDialog(FramelessDialog):
    library_changed = Signal()
    cover_for_track_changed = Signal()

    def __init__(
        self,
        repository: Repository,
        library: LibraryService,
        current_track_id: int | None,
        parent: QWidget | None = None,
        tab_index: int = 0,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("LibraryDialog")
        self.setWindowTitle("素材库")
        self.setMinimumSize(1080, 720)
        self.resize(1220, 800)
        self.repository = repository
        self.library = library
        self.autoeq_service: AutoEQService | None = None
        self.autoeq_panel: AutoEQPanel | None = None
        self._tab_loaded = [False, False, False, False]
        self._tab_dirty = [True, True, True, True]
        self._settings = QSettings(
            str(repository.db_path.parent / "settings.ini"), QSettings.IniFormat
        )
        self.current_track_id = current_track_id
        self._headphones: list[Headphone] = []
        self._curve_headphones: list[Headphone] = []
        self._photos: list[Photo] = []
        self._covers: list[Cover] = []
        self._assigned_photos: dict[int, list[str]] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 18, 28, 22)
        root.setSpacing(14)
        self.window_bar = WindowBar(self, "素材库", "集中管理耳机曲线、透明照片和专辑封面")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._build_curves_tab()
        self._photos_page = QWidget()
        self._covers_page = QWidget()
        self.tabs.addTab(self._photos_page, "耳机照片")
        self.tabs.addTab(self._covers_page, "专辑封面")
        self._build_autoeq_tab()
        for index, kind in enumerate(("curve", "photo", "albums", "settings")):
            self.tabs.setTabIcon(index, navigation_icon(kind, selected="accent"))
        self.tabs.setCurrentIndex(max(0, min(3, tab_index)))
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._ensure_tab(self.tabs.currentIndex())
        self.motion_enabled = True
        self.tab_transition = StackTransition(self.tabs, lambda: self.motion_enabled)

    # 曲线页

    def _build_curves_tab(self) -> None:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(16, 16, 16, 16)
        page_layout.setSpacing(12)
        toolbar = QHBoxLayout()
        import_button = QPushButton("导入曲线")
        import_button.setObjectName("AccentButton")
        import_button.clicked.connect(self._import_curves)
        self.curve_edit_button = QPushButton("编辑")
        self.curve_edit_button.setObjectName("GhostButton")
        self.curve_edit_button.clicked.connect(self._edit_curve)
        self.curve_delete_button = QPushButton("删除")
        self.curve_delete_button.setObjectName("DangerButton")
        self.curve_delete_button.clicked.connect(self._delete_curve)
        self.curve_filter_combo = QComboBox()
        self.curve_filter_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.curve_filter_combo.setMinimumContentsLength(6)
        self.curve_filter_combo.addItem("全部耳机", "all")
        self.curve_filter_combo.addItem("缺少照片", "no_photo")
        self.curve_filter_combo.addItem("已有照片", "has_photo")
        style_combo_popup(self.curve_filter_combo)
        self.curve_filter_combo.currentIndexChanged.connect(self._refresh_curves)
        toolbar.addWidget(import_button)
        toolbar.addStretch(1)
        toolbar.addWidget(QLabel("筛选"))
        toolbar.addWidget(self.curve_filter_combo)
        toolbar.addWidget(self.curve_edit_button)
        toolbar.addWidget(self.curve_delete_button)
        page_layout.addLayout(toolbar)
        legend = QLabel("绿点表示已有照片，灰点表示缺少照片。")
        legend.setObjectName("DialogMuted")
        page_layout.addWidget(legend)

        splitter = QSplitter(Qt.Horizontal)
        self.curve_list = QListWidget()
        self.curve_list.setObjectName("CurveList")
        self.curve_list.setSpacing(2)
        self.curve_list.setMinimumWidth(290)
        self.curve_list.setUniformItemSizes(True)
        self.curve_list.setWordWrap(False)
        self.curve_list.setTextElideMode(Qt.ElideMiddle)
        self.curve_list.itemSelectionChanged.connect(self._curve_selection_changed)
        self.curve_list.itemDoubleClicked.connect(lambda _: self._edit_curve())
        splitter.addWidget(self.curve_list)

        detail = QFrame()
        detail.setObjectName("Panel")
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(16, 16, 16, 16)
        detail_layout.setSpacing(10)
        self.curve_chart = CurveChart()
        self.curve_chart.setMinimumHeight(280)
        detail_layout.addWidget(self.curve_chart, 1)
        self.curve_name_label = ElidedLabel("还没有耳机曲线")
        self.curve_name_label.setObjectName("CurveNameLabel")
        self.curve_meta_label = QLabel("")
        self.curve_meta_label.setObjectName("CurveMetaLabel")
        self.curve_source_label = QLabel("")
        self.curve_source_label.setObjectName("CurveSourceLabel")
        self.curve_notes_label = QLabel("")
        self.curve_notes_label.setObjectName("CurveNotesLabel")
        self.curve_notes_label.setWordWrap(True)
        detail_layout.addWidget(self.curve_name_label)
        detail_layout.addWidget(self.curve_meta_label)
        detail_layout.addWidget(self.curve_source_label)
        detail_layout.addWidget(self.curve_notes_label)
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        page_layout.addWidget(splitter, 1)
        self.tabs.addTab(page, "耳机曲线")

    def _build_autoeq_tab(self) -> None:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        self._autoeq_page_layout = page_layout
        self.tabs.addTab(page, "AutoEQ 库")

    def _on_tab_changed(self, index: int) -> None:
        self._ensure_tab(index)

    def _ensure_autoeq_panel(self) -> None:
        if self.autoeq_panel is not None:
            return
        self.autoeq_service = AutoEQService(self.library.paths)
        self.autoeq_panel = AutoEQPanel(
            self.autoeq_service, self.repository, self.library
        )
        self.autoeq_panel.imported.connect(self._on_autoeq_imported)
        self._autoeq_page_layout.addWidget(self.autoeq_panel)
        self._tab_loaded[3] = False
        self._tab_dirty[3] = True

    def _ensure_tab(self, index: int) -> None:
        if index < 0:
            return
        if index == 3:
            self._ensure_autoeq_panel()
            if not self._tab_loaded[3] or self._tab_dirty[3]:
                self.autoeq_panel.refresh()
        elif not self._tab_loaded[index] or self._tab_dirty[index]:
            if index == 0:
                self._refresh_curves()
            elif index == 1:
                if not self._tab_loaded[1]:
                    self._build_photos_tab()
                self._refresh_photos()
            elif index == 2:
                if not self._tab_loaded[2]:
                    self._build_covers_tab()
                self._refresh_covers()
        self._tab_loaded[index] = True
        self._tab_dirty[index] = False

    def _mark_tabs_dirty(self, *indices: int) -> None:
        for index in indices:
            self._tab_dirty[index] = True

    def _refresh_tabs(self, *indices: int) -> None:
        self._mark_tabs_dirty(*indices)
        current = self.tabs.currentIndex()
        if current in indices or not self._tab_loaded[current]:
            self._ensure_tab(current)

    def _on_autoeq_imported(self) -> None:
        self._mark_tabs_dirty(0, 1)
        self.library_changed.emit()

    def _refresh_curves(self) -> None:
        selected_id = self._selected_curve_id()
        self._headphones = self.repository.list_headphones()
        mode = self.curve_filter_combo.currentData() if hasattr(self, "curve_filter_combo") else "all"
        if mode == "no_photo":
            self._curve_headphones = [h for h in self._headphones if h.photo is None]
        elif mode == "has_photo":
            self._curve_headphones = [h for h in self._headphones if h.photo is not None]
        else:
            self._curve_headphones = list(self._headphones)
        self.curve_list.blockSignals(True)
        self.curve_list.clear()
        selected_row = 0
        row_height = QFontMetrics(self.curve_list.font()).height() * 2 + 22
        for index, headphone in enumerate(self._curve_headphones):
            summary = curve_summary_from_fields(headphone)
            photo_state = "已有照片" if headphone.photo is not None else "缺少照片"
            item = QListWidgetItem()
            item.setData(Qt.UserRole, headphone.id)
            item.setSizeHint(QSize(0, row_height))
            item.setToolTip(
                "\n".join(
                    part
                    for part in (
                        headphone.name,
                        curve_summary_from_fields(headphone),
                        photo_state,
                        headphone.measurement_source,
                        headphone.notes,
                    )
                    if part
                )
            )
            self.curve_list.addItem(item)
            self.curve_list.setItemWidget(
                item,
                CurveRowWidget(
                    headphone.name,
                    summary,
                    headphone.photo is not None,
                    row_height,
                ),
            )
            if headphone.id == selected_id:
                selected_row = index
        self.curve_list.blockSignals(False)
        if self._curve_headphones:
            self.curve_list.setCurrentRow(selected_row)
        self._curve_selection_changed()

    def _selected_curve_id(self) -> int | None:
        item = self.curve_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.UserRole)

    def _selected_headphone(self) -> Headphone | None:
        headphone_id = self._selected_curve_id()
        if headphone_id is None:
            return None
        for headphone in self._curve_headphones:
            if headphone.id == headphone_id:
                return headphone
        return None

    def _curve_selection_changed(self) -> None:
        headphone = self._selected_headphone()
        has_selection = headphone is not None
        self.curve_edit_button.setEnabled(has_selection)
        self.curve_delete_button.setEnabled(has_selection)
        if headphone is None:
            self.curve_name_label.setText("还没有耳机曲线")
            self.curve_meta_label.setText("点击导入曲线，软件会自动识别 CSV 或 TXT 频响数据")
            self.curve_source_label.setText("")
            self.curve_notes_label.setText("")
            self.curve_chart.set_curves([])
            return
        self.curve_name_label.setText(headphone.name)
        self.curve_meta_label.setText(
            f"{format_frequency(headphone.f_min)} 至 {format_frequency(headphone.f_max)}，"
            f"{headphone.point_count} 个数据点"
        )
        self.curve_source_label.setText(
            f"测量来源：{headphone.measurement_source}" if headphone.measurement_source else "测量来源：未填写"
        )
        notes = headphone.notes or "备注：暂无"
        photo_state = "已关联照片" if headphone.photo else "尚未关联照片"
        self.curve_notes_label.setText(f"{notes}\n{photo_state}")
        try:
            curve = load_curve_file(headphone.curve_path)
            normalized = curve.normalized(1000.0, require_anchor=False)
            self.curve_chart.set_curves(
                [ChartCurve(headphone.name, normalized, QColor(COLORS["accent"]))]
            )
        except Exception as exc:
            self.curve_chart.set_curves([])
            self.curve_notes_label.setText(f"无法预览曲线：{exc}")

    def _import_curves(self) -> None:
        files = choose_open_files(
            self,
            "导入频响曲线",
            "频响曲线 (*.csv *.txt);;所有文件 (*)",
            "curves",
            settings=self._settings,
        )
        if not files:
            return
        errors: list[str] = []
        imported = 0
        for file in files:
            try:
                self.library.import_curve(file)
                imported += 1
            except Exception as exc:
                errors.append(f"{Path(file).name}：{exc}")
        self._refresh_tabs(0, 1)
        self.library_changed.emit()
        if errors:
            QMessageBox.warning(
                self,
                "部分曲线导入失败",
                f"成功导入 {imported} 个，失败 {len(errors)} 个。\n\n" + "\n".join(errors[:8]),
            )

    def _edit_curve(self) -> None:
        headphone = self._selected_headphone()
        if headphone is None:
            return
        dialog = HeadphoneEditDialog(headphone, self)
        if dialog.exec() != QDialog.Accepted:
            return
        name, source, notes = dialog.values()
        self.repository.update_headphone(headphone.id, name, source, notes)
        self._refresh_tabs(0, 1)
        self.library_changed.emit()

    def _delete_curve(self) -> None:
        headphone = self._selected_headphone()
        if headphone is None:
            return
        answer = QMessageBox.question(
            self,
            "删除耳机曲线",
            f"确定删除“{headphone.name}”吗？\n时间轴里引用它的段落会变回原声。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.library.delete_headphone(headphone.id)
        self._refresh_tabs(0, 1)
        self.library_changed.emit()

    # 照片页

    def _build_photos_tab(self) -> None:
        page_layout = QVBoxLayout(self._photos_page)
        page_layout.setContentsMargins(16, 16, 16, 16)
        page_layout.setSpacing(12)

        toolbar = QHBoxLayout()
        import_button = QPushButton("导入照片")
        import_button.setObjectName("AccentButton")
        import_button.clicked.connect(self._import_photos)
        toolbar.addWidget(import_button)
        toolbar.addSpacing(12)
        toolbar.addWidget(QLabel("关联到耳机"))
        self.photo_headphone_combo = QComboBox()
        self.photo_headphone_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.photo_headphone_combo.setMinimumContentsLength(8)
        style_combo_popup(self.photo_headphone_combo)
        self.photo_headphone_combo.setMinimumWidth(210)
        self.photo_headphone_combo.currentIndexChanged.connect(
            self._update_photo_action_buttons
        )
        toolbar.addWidget(self.photo_headphone_combo)
        self.photo_assign_button = QPushButton("分配照片")
        self.photo_assign_button.setObjectName("GhostButton")
        self.photo_assign_button.clicked.connect(self._assign_photo)
        toolbar.addWidget(self.photo_assign_button)
        self.photo_clear_button = QPushButton("取消分配")
        self.photo_clear_button.setObjectName("GhostButton")
        self.photo_clear_button.clicked.connect(self._clear_photo)
        toolbar.addWidget(self.photo_clear_button)
        toolbar.addStretch(1)
        self.photo_delete_button = QPushButton("删除")
        self.photo_delete_button.setObjectName("DangerButton")
        self.photo_delete_button.clicked.connect(self._delete_photo)
        toolbar.addWidget(self.photo_delete_button)
        page_layout.addLayout(toolbar)

        hint = QLabel(
            "透明背景建议使用 PNG 或 WebP。没有透明通道的图片会标记出来。"
            "左上角绿点表示已配对，灰点表示未配对。"
        )
        hint.setObjectName("DialogMuted")
        page_layout.addWidget(hint)

        splitter = QSplitter(Qt.Horizontal)
        self.photo_list = QListWidget()
        self.photo_list.setObjectName("LibraryGrid")
        self.photo_list.setViewMode(QListWidget.IconMode)
        self.photo_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.photo_list.wheel_notch_pixels = 72
        self.photo_list.setIconSize(QSize(150, 150))
        self.photo_list.setGridSize(QSize(196, 214))
        self.photo_list.setResizeMode(QListWidget.Adjust)
        self.photo_list.setMovement(QListWidget.Static)
        self.photo_list.setUniformItemSizes(True)
        self.photo_list.setWordWrap(False)
        self.photo_list.setTextElideMode(Qt.ElideMiddle)
        self.photo_list.setSpacing(8)
        self.photo_list.setMinimumWidth(520)
        self.photo_list.itemSelectionChanged.connect(self._photo_selection_changed)
        splitter.addWidget(self.photo_list)

        side = QFrame()
        side.setObjectName("Panel")
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(16, 16, 16, 16)
        side_layout.setSpacing(10)
        self.photo_preview = QLabel()
        self.photo_preview.setAlignment(Qt.AlignCenter)
        self.photo_preview.setMinimumSize(240, 240)
        self.photo_preview.setStyleSheet(
            f"background: {COLORS['ink']}; border: 1px solid {COLORS['border']};"
            " border-radius: 10px;"
        )
        side_layout.addWidget(self.photo_preview, 1)
        self.photo_name_label = ElidedLabel("选择一张照片查看")
        self.photo_name_label.setObjectName("PhotoNameLabel")
        self.photo_info_label = QLabel("")
        self.photo_info_label.setObjectName("PhotoInfoLabel")
        self.photo_info_label.setWordWrap(True)
        side_layout.addWidget(self.photo_name_label)
        side_layout.addWidget(self.photo_info_label)
        splitter.addWidget(side)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        page_layout.addWidget(splitter, 1)

    def _refresh_photos(self) -> None:
        selected_id = self._selected_photo_id()
        self._photos = self.repository.list_photos()
        self._headphones = self.repository.list_headphones()
        self._assigned_photos = {}
        for headphone in self._headphones:
            if headphone.photo is not None:
                self._assigned_photos.setdefault(headphone.photo.id, []).append(headphone.name)

        self.photo_list.blockSignals(True)
        self.photo_list.clear()
        selected_row = 0
        for index, photo in enumerate(self._photos):
            alpha_text = "透明背景" if photo.has_alpha else "无透明通道"
            assigned = self._assigned_photos.get(photo.id, [])
            status_color = STATUS_GREEN if assigned else STATUS_GRAY
            item = QListWidgetItem(
                make_image_qicon(
                    photo.path,
                    150,
                    checker=True,
                    status_color=status_color,
                ),
                f"{_display_image_name(photo.name)}\n{alpha_text}",
            )
            item.setData(Qt.UserRole, photo.id)
            item.setToolTip(
                f"{photo.name}\n{photo.width} x {photo.height}\n{alpha_text}"
                + (f"\n已分配给：{'、'.join(assigned)}" if assigned else "\n尚未分配")
            )
            self.photo_list.addItem(item)
            if photo.id == selected_id:
                selected_row = index

        self.photo_headphone_combo.blockSignals(True)
        self.photo_headphone_combo.clear()
        self.photo_headphone_combo.addItem("未匹配", None)
        for headphone in self._headphones:
            self.photo_headphone_combo.addItem(headphone.name, headphone.id)
        self.photo_headphone_combo.blockSignals(False)
        style_combo_popup(self.photo_headphone_combo)

        if self._photos:
            self.photo_list.setCurrentRow(selected_row)
        self.photo_list.blockSignals(False)
        self._photo_selection_changed()

    def _selected_photo_id(self) -> int | None:
        item = self.photo_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _selected_photo(self) -> Photo | None:
        photo_id = self._selected_photo_id()
        if photo_id is None:
            return None
        for photo in self._photos:
            if photo.id == photo_id:
                return photo
        return None

    def _selected_assignment_headphone(self) -> Headphone | None:
        headphone_id = self.photo_headphone_combo.currentData()
        if headphone_id is None:
            return None
        for headphone in self._headphones:
            if headphone.id == headphone_id:
                return headphone
        return None

    def _set_photo_combo_for_selection(self, photo: Photo | None) -> None:
        matched = None
        if photo is not None:
            matched = next(
                (
                    headphone
                    for headphone in self._headphones
                    if headphone.photo_id == photo.id
                ),
                None,
            )
        self.photo_headphone_combo.blockSignals(True)
        index = self.photo_headphone_combo.findData(
            matched.id if matched is not None else None
        )
        self.photo_headphone_combo.setCurrentIndex(index if index >= 0 else 0)
        self.photo_headphone_combo.blockSignals(False)

    def _update_photo_action_buttons(self, *_args) -> None:
        photo = self._selected_photo()
        headphone = self._selected_assignment_headphone()
        self.photo_assign_button.setEnabled(photo is not None and headphone is not None)
        self.photo_clear_button.setEnabled(
            photo is not None
            and headphone is not None
            and headphone.photo_id == photo.id
        )
        self.photo_delete_button.setEnabled(photo is not None)

    def _photo_selection_changed(self) -> None:
        photo = self._selected_photo()
        self._set_photo_combo_for_selection(photo)
        self._update_photo_action_buttons()
        if photo is None:
            self.photo_preview.clear()
            self.photo_preview.setText("还没有照片")
            self.photo_name_label.setText("选择一张照片查看")
            self.photo_info_label.setText(
                "点击导入照片，软件会将图片保存到本地照片库。"
            )
            return
        icon = make_image_icon(photo.path, 300, checker=True)
        self.photo_preview.setPixmap(icon)
        assigned = self._assigned_photos.get(photo.id, [])
        alpha_text = "有透明通道" if photo.has_alpha else "没有透明通道"
        self.photo_name_label.setText(photo.name)
        self.photo_info_label.setText(
            f"{photo.width} x {photo.height}，{alpha_text}\n"
            + (f"已分配给：{'、'.join(assigned)}" if assigned else "尚未分配给耳机")
        )

    def _import_photos(self) -> None:
        files = choose_open_files(
            self,
            "导入耳机照片",
            "图片 (*.png *.webp *.jpg *.jpeg);;所有文件 (*)",
            "photos",
            settings=self._settings,
        )
        if not files:
            return
        errors: list[str] = []
        for file in files:
            try:
                self.library.import_photo(file)
            except Exception as exc:
                errors.append(f"{Path(file).name}：{exc}")
        self._refresh_tabs(1, 0)
        self.library_changed.emit()
        if errors:
            QMessageBox.warning(
                self,
                "部分照片导入失败",
                "\n".join(errors[:8]),
            )

    def _assign_photo(self) -> None:
        photo = self._selected_photo()
        headphone = self._selected_assignment_headphone()
        if photo is None or headphone is None:
            return
        self.repository.assign_photo(headphone.id, photo.id)
        self._refresh_tabs(1, 0)
        self.library_changed.emit()

    def _clear_photo(self) -> None:
        photo = self._selected_photo()
        headphone = self._selected_assignment_headphone()
        if photo is None or headphone is None:
            return
        if headphone.photo_id != photo.id:
            QMessageBox.information(
                self,
                "没有可取消的分配",
                f"“{headphone.name}”当前没有使用这张照片。",
            )
            return
        self.repository.assign_photo(headphone.id, None)
        self._refresh_tabs(1, 0)
        self.library_changed.emit()

    def _delete_photo(self) -> None:
        photo = self._selected_photo()
        if photo is None:
            return
        answer = QMessageBox.question(
            self,
            "删除照片",
            f"确定删除“{photo.name}”吗？\n使用它的耳机将变回无照片状态。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.library.delete_photo(photo.id)
        self._refresh_tabs(1, 0)
        self.library_changed.emit()

    # 封面页

    def _build_covers_tab(self) -> None:
        page_layout = QVBoxLayout(self._covers_page)
        page_layout.setContentsMargins(16, 16, 16, 16)
        page_layout.setSpacing(12)
        toolbar = QHBoxLayout()
        import_button = QPushButton("导入封面")
        import_button.setObjectName("AccentButton")
        import_button.clicked.connect(self._import_covers)
        toolbar.addWidget(import_button)
        self.cover_use_button = QPushButton("设为当前歌曲封面")
        self.cover_use_button.setObjectName("GhostButton")
        self.cover_use_button.clicked.connect(self._use_cover)
        toolbar.addWidget(self.cover_use_button)
        toolbar.addStretch(1)
        self.cover_delete_button = QPushButton("删除")
        self.cover_delete_button.setObjectName("DangerButton")
        self.cover_delete_button.clicked.connect(self._delete_cover)
        toolbar.addWidget(self.cover_delete_button)
        page_layout.addLayout(toolbar)
        hint = QLabel("歌曲导入时会自动读取内嵌封面。这里可以补充封面库并切换当前歌曲封面。")
        hint.setObjectName("DialogMuted")
        page_layout.addWidget(hint)
        self.cover_list = QListWidget()
        self.cover_list.setObjectName("LibraryGrid")
        self.cover_list.setViewMode(QListWidget.IconMode)
        self.cover_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.cover_list.wheel_notch_pixels = 72
        self.cover_list.setIconSize(QSize(170, 170))
        self.cover_list.setGridSize(QSize(220, 246))
        self.cover_list.setResizeMode(QListWidget.Adjust)
        self.cover_list.setMovement(QListWidget.Static)
        self.cover_list.setUniformItemSizes(True)
        self.cover_list.setWordWrap(False)
        self.cover_list.setTextElideMode(Qt.ElideMiddle)
        self.cover_list.setSpacing(8)
        self.cover_list.itemSelectionChanged.connect(self._cover_selection_changed)
        page_layout.addWidget(self.cover_list, 1)

    def _refresh_covers(self) -> None:
        selected_id = self._selected_cover_id()
        self._covers = self.repository.list_covers()
        self.cover_list.blockSignals(True)
        self.cover_list.clear()
        selected_row = 0
        for index, cover in enumerate(self._covers):
            item = QListWidgetItem(
                make_image_qicon(cover.path, 170, checker=False),
                f"{_display_image_name(cover.name)}\n{cover.width} x {cover.height}",
            )
            item.setData(Qt.UserRole, cover.id)
            item.setToolTip(f"{cover.name}\n{cover.width} x {cover.height}")
            self.cover_list.addItem(item)
            if cover.id == selected_id:
                selected_row = index
        self.cover_list.blockSignals(False)
        if self._covers:
            self.cover_list.setCurrentRow(selected_row)
        self._cover_selection_changed()

    def _selected_cover_id(self) -> int | None:
        item = self.cover_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _selected_cover(self) -> Cover | None:
        cover_id = self._selected_cover_id()
        if cover_id is None:
            return None
        for cover in self._covers:
            if cover.id == cover_id:
                return cover
        return None

    def _cover_selection_changed(self) -> None:
        has_cover = self._selected_cover() is not None
        self.cover_use_button.setEnabled(has_cover and self.current_track_id is not None)
        self.cover_delete_button.setEnabled(has_cover)

    def _import_covers(self) -> None:
        files = choose_open_files(
            self,
            "导入专辑封面",
            "图片 (*.png *.webp *.jpg *.jpeg);;所有文件 (*)",
            "covers",
            settings=self._settings,
        )
        if not files:
            return
        errors: list[str] = []
        for file in files:
            try:
                self.library.import_cover(file)
            except Exception as exc:
                errors.append(f"{Path(file).name}：{exc}")
        self._refresh_tabs(2)
        self.library_changed.emit()
        if errors:
            QMessageBox.warning(self, "部分封面导入失败", "\n".join(errors[:8]))

    def _use_cover(self) -> None:
        cover = self._selected_cover()
        if cover is None or self.current_track_id is None:
            return
        self.library.set_track_cover(self.current_track_id, cover.id)
        self.cover_for_track_changed.emit()
        self.library_changed.emit()

    def _delete_cover(self) -> None:
        cover = self._selected_cover()
        if cover is None:
            return
        answer = QMessageBox.question(
            self,
            "删除封面",
            f"确定删除“{cover.name}”吗？\n使用它的歌曲会暂时没有封面。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.library.delete_cover(cover.id)
        self._refresh_tabs(2)
        self.library_changed.emit()

    def _refresh_all(self) -> None:
        self._mark_tabs_dirty(0, 1, 2, 3)
        self._ensure_tab(self.tabs.currentIndex())


def curve_summary_from_fields(headphone: Headphone) -> str:
    return f"{format_frequency(headphone.f_min)} 至 {format_frequency(headphone.f_max)}，{headphone.point_count} 个点"
