"""设置对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFontComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..paths import AppPaths, package_asset
from .app_dialogs import FramelessDialog, WindowBar
from .shortcuts import ShortcutEditor
from .theme import (
    MAX_FONT_SIZE,
    MIN_FONT_SIZE,
    THEME_OPTIONS,
    style_combo_popup,
)


class SettingsDialog(FramelessDialog):
    def __init__(
        self,
        paths: AppPaths,
        font_family: str,
        font_size: int,
        wheel_enabled: bool = False,
        theme: str = "blue",
        shortcuts: dict[str, list[str]] | None = None,
        close_action: str = "exit",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.paths = paths
        self.setWindowTitle("设置")
        self.setMinimumSize(760, 700)
        self.resize(800, 780)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(14)
        self.window_bar = WindowBar(self, "设置")
        self.attach_window_bar(self.window_bar)
        root.addWidget(self.window_bar)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("SettingsTabs")
        root.addWidget(self.tabs, 1)

        general = QWidget()
        general_layout = QVBoxLayout(general)
        general_layout.setContentsMargins(0, 12, 0, 4)
        general_layout.setSpacing(14)

        font_panel = QFrame()
        font_panel.setObjectName("Panel")
        font_layout = QFormLayout(font_panel)
        font_layout.setContentsMargins(18, 16, 18, 16)
        font_layout.setHorizontalSpacing(18)
        font_layout.setVerticalSpacing(12)

        self.theme_combo = QComboBox()
        for key, label in THEME_OPTIONS:
            self.theme_combo.addItem(label, key)
        theme_index = self.theme_combo.findData(theme)
        if theme_index >= 0:
            self.theme_combo.setCurrentIndex(theme_index)
        style_combo_popup(self.theme_combo)
        font_layout.addRow("界面配色", self.theme_combo)

        self.font_combo = QFontComboBox()
        self.font_combo.setCurrentFont(QFont(font_family))
        style_combo_popup(self.font_combo)
        font_layout.addRow("界面字体", self.font_combo)

        self.font_size = QSpinBox()
        self.font_size.setRange(MIN_FONT_SIZE, MAX_FONT_SIZE)
        self.font_size.setValue(font_size)
        self.font_size.setSuffix(" px")
        font_layout.addRow("界面字号", self.font_size)
        general_layout.addWidget(font_panel)

        wheel_panel = QFrame()
        wheel_panel.setObjectName("Panel")
        wheel_layout = QVBoxLayout(wheel_panel)
        wheel_layout.setContentsMargins(18, 14, 18, 14)
        wheel_layout.setSpacing(6)
        self.wheel_checkbox = QCheckBox("允许鼠标滚轮修改下拉框、数值框和滑块")
        self.wheel_checkbox.setChecked(bool(wheel_enabled))
        wheel_layout.addWidget(self.wheel_checkbox)
        wheel_note = QLabel("默认关闭。关闭后，滚轮不会误改右侧边栏的音量、段落淡化、输出设备等选项。")
        wheel_note.setObjectName("DialogMuted")
        wheel_note.setWordWrap(True)
        wheel_layout.addWidget(wheel_note)
        general_layout.addWidget(wheel_panel)

        close_panel = QFrame()
        close_panel.setObjectName("Panel")
        close_layout = QVBoxLayout(close_panel)
        close_layout.setContentsMargins(18, 14, 18, 14)
        close_layout.setSpacing(8)
        close_title = QLabel("关闭窗口时")
        close_title.setObjectName("SideTitle")
        close_layout.addWidget(close_title)
        self.close_action_combo = QComboBox()
        self.close_action_combo.addItem("直接退出程序", "exit")
        self.close_action_combo.addItem("隐藏到托盘，继续播放", "tray")
        close_index = self.close_action_combo.findData(close_action)
        if close_index >= 0:
            self.close_action_combo.setCurrentIndex(close_index)
        style_combo_popup(self.close_action_combo)
        close_layout.addWidget(self.close_action_combo)
        close_note = QLabel(
            "选择隐藏到托盘后，关闭窗口不会停止音乐。单击或双击托盘图标可以重新打开，"
            "右键托盘图标可以播放、切歌或真正退出。"
        )
        close_note.setObjectName("DialogMuted")
        close_note.setWordWrap(True)
        close_layout.addWidget(close_note)
        general_layout.addWidget(close_panel)

        data_panel = QFrame()
        data_panel.setObjectName("Panel")
        data_layout = QVBoxLayout(data_panel)
        data_layout.setContentsMargins(18, 16, 18, 16)
        data_layout.setSpacing(8)

        data_title = QLabel("数据目录")
        data_title.setObjectName("SideTitle")
        data_layout.addWidget(data_title)
        self.data_label = QLabel(str(paths.root))
        self.data_label.setObjectName("PanelPath")
        self.data_label.setWordWrap(True)
        self.data_label.setTextInteractionFlags(
            self.data_label.textInteractionFlags() | Qt.TextSelectableByMouse
        )
        data_layout.addWidget(self.data_label)

        info = QLabel(
            "设置、曲线、耳机照片、封面、歌曲记录和歌单都保存在这里。"
            "更新程序不会删除这个目录。每天首次启动时会在 backups 中保留数据库备份。"
        )
        info.setObjectName("DialogMuted")
        info.setWordWrap(True)
        data_layout.addWidget(info)

        row = QHBoxLayout()
        open_button = QPushButton("打开数据目录")
        open_button.setObjectName("GhostButton")
        open_button.clicked.connect(self._open_data_dir)
        row.addWidget(open_button)
        license_button = QPushButton("第三方许可")
        license_button.setObjectName("GhostButton")
        license_button.clicked.connect(self._open_license_file)
        row.addWidget(license_button)
        row.addStretch(1)
        data_layout.addLayout(row)
        general_layout.addWidget(data_panel)
        general_layout.addStretch(1)
        self.tabs.addTab(general, "常规")

        self.shortcut_page = QWidget()
        shortcut_layout = QVBoxLayout(self.shortcut_page)
        shortcut_layout.setContentsMargins(0, 12, 0, 4)
        self.shortcut_editor = ShortcutEditor(shortcuts, self.shortcut_page)
        shortcut_layout.addWidget(self.shortcut_editor)
        self.tabs.addTab(self.shortcut_page, "快捷键")

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok_button = buttons.button(QDialogButtonBox.Ok)
        if self.ok_button is not None:
            self.ok_button.setText("应用")
        cancel_button = buttons.button(QDialogButtonBox.Cancel)
        if cancel_button is not None:
            cancel_button.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.shortcut_editor.changed.connect(self._update_apply_state)
        self._update_apply_state()

    def _update_apply_state(self) -> None:
        if self.ok_button is not None:
            self.ok_button.setEnabled(not self.shortcut_editor.has_conflicts())

    def accept(self) -> None:
        if self.shortcut_editor.has_conflicts():
            self.tabs.setCurrentWidget(self.shortcut_page)
            return
        super().accept()

    def values(
        self,
    ) -> tuple[str, int, bool, str, dict[str, list[str]], str]:
        return (
            self.font_combo.currentFont().family(),
            int(self.font_size.value()),
            bool(self.wheel_checkbox.isChecked()),
            str(self.theme_combo.currentData() or "blue"),
            self.shortcut_editor.bindings(),
            str(self.close_action_combo.currentData() or "exit"),
        )

    def _open_data_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root)))

    def _open_license_file(self) -> None:
        notice = package_asset("THIRD_PARTY_NOTICES.txt")
        if notice.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(notice)))
