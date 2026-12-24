"""可配置快捷键、快捷键编辑器和快捷键帮助。"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .app_dialogs import FramelessDialog, WindowBar
from .theme import COLORS


@dataclass(frozen=True)
class ShortcutAction:
    id: str
    label: str
    group: str
    defaults: tuple[str, ...]
    allow_in_input: bool = False


SHORTCUT_ACTIONS = (
    ShortcutAction("play_pause", "播放/暂停", "播放控制", ("Space",)),
    ShortcutAction("previous_track", "上一首", "播放控制", ("Ctrl+Left",)),
    ShortcutAction("next_track", "下一首", "播放控制", ("Ctrl+Right",)),
    ShortcutAction("seek_back", "后退 5 秒", "播放控制", ("Left",)),
    ShortcutAction("seek_forward", "前进 5 秒", "播放控制", ("Right",)),
    ShortcutAction("seek_back_fine", "微调后退 1 秒", "播放控制", ("Shift+Left",)),
    ShortcutAction("seek_forward_fine", "微调前进 1 秒", "播放控制", ("Shift+Right",)),
    ShortcutAction("volume_down", "音量减小", "播放控制", ("Ctrl+Down",)),
    ShortcutAction("volume_up", "音量增大", "播放控制", ("Ctrl+Up",)),
    ShortcutAction("mute", "静音", "播放控制", ("M",)),
    ShortcutAction("cycle_play_mode", "切换播放模式", "播放控制", ("Ctrl+P",)),
    ShortcutAction("ab_toggle", "切换原声/云试听", "试听与时间轴", ("Enter", "Q")),
    ShortcutAction("split", "在播放头分割", "试听与时间轴", ("K",)),
    ShortcutAction("delete_segment", "删除当前段", "试听与时间轴", ("Delete",)),
    ShortcutAction("jump_start", "跳到开头", "试听与时间轴", ("Home",)),
    ShortcutAction("jump_end", "跳到结尾", "试听与时间轴", ("End",)),
    ShortcutAction("previous_segment", "上一段", "试听与时间轴", ("PgUp",)),
    ShortcutAction("next_segment", "下一段", "试听与时间轴", ("PgDown",)),
    ShortcutAction("undo_timeline", "撤销时间轴", "试听与时间轴", ("Ctrl+Z",)),
    ShortcutAction("redo_timeline", "重做时间轴", "试听与时间轴", ("Ctrl+Y",)),
    ShortcutAction("favorite", "喜欢当前歌曲", "音乐库", ("F",)),
    ShortcutAction("focus_search", "聚焦搜索框", "音乐库", ("Ctrl+F",)),
    ShortcutAction("play_selected", "播放所选歌曲", "音乐库", ("Ctrl+Enter",)),
    ShortcutAction("add_tracks", "添加歌曲", "音乐库", ("Ctrl+O",)),
    ShortcutAction("import_folder", "导入文件夹", "音乐库", ("Ctrl+Shift+O",)),
    ShortcutAction("toggle_sidebar", "收起/展开右栏", "界面", ("Ctrl+B",)),
    ShortcutAction("open_settings", "打开设置", "界面", ("Ctrl+,",)),
    ShortcutAction(
        "shortcut_help", "快捷键帮助", "界面", ("F1",), allow_in_input=True
    ),
)

ACTIONS_BY_ID = {action.id: action for action in SHORTCUT_ACTIONS}
GROUPS = tuple(dict.fromkeys(action.group for action in SHORTCUT_ACTIONS))


def default_bindings() -> dict[str, list[str]]:
    return {action.id: list(action.defaults) for action in SHORTCUT_ACTIONS}


def normalize_sequence(sequence: str | QKeySequence) -> str:
    text = QKeySequence(sequence).toString(QKeySequence.PortableText)
    # Windows 主键盘回车是 Return，小键盘是 Enter。统一存成 Enter，事件过滤里两者都匹配。
    return text.replace("Return", "Enter")


def pretty_sequence(sequence: str | QKeySequence) -> str:
    text = normalize_sequence(sequence)
    return (
        text.replace("PgUp", "PageUp")
        .replace("PgDown", "PageDown")
        .replace("Del", "Delete")
    )


def format_keys(sequences: list[str]) -> str:
    if not sequences:
        return "未设置"
    return "、".join(pretty_sequence(sequence) for sequence in sequences)


def load_shortcut_bindings(settings_path: Path | str) -> dict[str, list[str]]:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    result = default_bindings()
    for action in SHORTCUT_ACTIONS:
        key = f"ui/shortcuts/{action.id}"
        if not settings.contains(key):
            continue
        raw = str(settings.value(key, "") or "")
        try:
            parsed = json.loads(raw) if raw else []
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = list(action.defaults)
        if not isinstance(parsed, list):
            parsed = list(action.defaults)
        result[action.id] = [
            normalize_sequence(sequence)
            for sequence in parsed
            if str(sequence).strip()
        ][:2]
    return result


def save_shortcut_bindings(
    settings_path: Path | str, bindings: dict[str, list[str]]
) -> None:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    for action in SHORTCUT_ACTIONS:
        sequences = bindings.get(action.id, list(action.defaults))
        cleaned = [
            normalize_sequence(sequence)
            for sequence in sequences
            if str(sequence).strip()
        ][:2]
        settings.setValue(
            f"ui/shortcuts/{action.id}",
            json.dumps(cleaned, ensure_ascii=False),
        )
    settings.sync()


class ShortcutManager(QObject):
    """捕获主窗口按键，在输入框里自动让出按键，并避免按钮抢先响应回车。"""

    REPEATABLE = {
        "seek_back",
        "seek_forward",
        "seek_back_fine",
        "seek_forward_fine",
        "volume_down",
        "volume_up",
    }

    def __init__(self, parent, callback) -> None:
        super().__init__(parent)
        self._parent = parent
        self._callback = callback
        self._sequence_to_action: dict[str, str] = {}
        self._bindings = default_bindings()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def set_bindings(self, bindings: dict[str, list[str]]) -> None:
        self._bindings = {
            action.id: list(bindings.get(action.id, action.defaults))
            for action in SHORTCUT_ACTIONS
        }
        sequence_to_action: dict[str, str] = {}
        for action in SHORTCUT_ACTIONS:
            for sequence in self._bindings.get(action.id, []):
                normalized = normalize_sequence(sequence)
                if not normalized or normalized in sequence_to_action:
                    continue
                sequence_to_action[normalized] = action.id
        self._sequence_to_action = sequence_to_action

    def eventFilter(self, watched, event) -> bool:
        if event.type() != QEvent.KeyPress:
            return False
        if self._parent is None or not self._parent.isActiveWindow():
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        sequence = normalize_sequence(QKeySequence(event.keyCombination()))
        action_id = self._sequence_to_action.get(sequence)
        if action_id is None:
            return False
        action = ACTIONS_BY_ID.get(action_id)
        if action is not None and not action.allow_in_input and self._typing():
            return False
        if event.isAutoRepeat() and action_id not in self.REPEATABLE:
            return True
        self._callback(action_id)
        return True

    @staticmethod
    def _typing() -> bool:
        focused = QApplication.focusWidget()
        if focused is None:
            return False
        if isinstance(
            focused,
            (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox),
        ):
            return True
        return isinstance(focused, QComboBox) and focused.isEditable()


class ShortcutEditor(QWidget):
    changed = Signal()

    def __init__(
        self, bindings: dict[str, list[str]] | None = None, parent=None
    ) -> None:
        super().__init__(parent)
        self._fields: dict[str, tuple[QKeySequenceEdit, QKeySequenceEdit]] = {}
        self._conflicts: dict[str, list[tuple[str, QKeySequenceEdit]]] = {}
        current = default_bindings()
        if bindings:
            for action in SHORTCUT_ACTIONS:
                current[action.id] = list(
                    bindings.get(action.id, action.defaults)
                )[:2]

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        note = QLabel(
            "点击输入框后直接按新的组合键。按 Esc 取消录制，点输入框右侧的清除按钮可以取消绑定。"
            "快捷键只在主窗口生效，搜索框、输入框和弹窗中不会抢键。"
        )
        note.setObjectName("DialogMuted")
        note.setWordWrap(True)
        top.addWidget(note, 1)
        reset = QPushButton("恢复全部默认")
        reset.setObjectName("GhostButton")
        reset.clicked.connect(self.reset_defaults)
        top.addWidget(reset)
        layout.addLayout(top)

        scroll = QScrollArea()
        scroll.setObjectName("ShortcutScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.viewport().setObjectName("ShortcutViewport")
        content = QWidget()
        content.setObjectName("ShortcutContent")
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 4, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        grid.addWidget(self._muted_label("动作"), 0, 0)
        grid.addWidget(self._muted_label("主键"), 0, 1)
        grid.addWidget(self._muted_label("备用键"), 0, 2)
        row = 1
        current_group = ""
        for action in SHORTCUT_ACTIONS:
            if action.group != current_group:
                current_group = action.group
                group_label = QLabel(current_group)
                group_label.setObjectName("DialogSourceLabel")
                grid.addWidget(group_label, row, 0, 1, 3)
                row += 1
            label = QLabel(action.label)
            grid.addWidget(label, row, 0)
            primary = self._edit(current[action.id], 0)
            secondary = self._edit(current[action.id], 1)
            grid.addWidget(primary, row, 1)
            grid.addWidget(secondary, row, 2)
            self._fields[action.id] = (primary, secondary)
            row += 1
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self._attach_validation()

        self.warning = QLabel("")
        self.warning.setObjectName("DialogWarningLabel")
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self._validate()

    @staticmethod
    def _muted_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("SideMuted")
        return label

    @staticmethod
    def _edit(sequences: list[str], index: int) -> QKeySequenceEdit:
        edit = QKeySequenceEdit()
        edit.setMaximumSequenceLength(1)
        edit.setClearButtonEnabled(True)
        edit.setMinimumWidth(130)
        value = sequences[index] if index < len(sequences) else ""
        edit.setKeySequence(QKeySequence(normalize_sequence(value)))
        return edit

    def _attach_validation(self) -> None:
        for primary, secondary in self._fields.values():
            for edit in (primary, secondary):
                edit.keySequenceChanged.connect(
                    lambda _sequence, field=edit: self._on_sequence_changed(field)
                )

    def _on_sequence_changed(self, edit: QKeySequenceEdit) -> None:
        current = edit.keySequence()
        normalized = normalize_sequence(current)
        if current.toString(QKeySequence.PortableText) != normalized:
            edit.blockSignals(True)
            edit.setKeySequence(QKeySequence(normalized))
            edit.blockSignals(False)
        self._validate()

    def _validate(self, *_args) -> None:
        counts: dict[str, list[tuple[str, QKeySequenceEdit]]] = {}
        for action in SHORTCUT_ACTIONS:
            for edit in self._fields[action.id]:
                text = normalize_sequence(edit.keySequence())
                if not text:
                    continue
                counts.setdefault(text, []).append((action.label, edit))
        self._conflicts = {
            text: uses for text, uses in counts.items() if len(uses) > 1
        }
        conflict_texts = set(self._conflicts)
        for primary, secondary in self._fields.values():
            for edit in (primary, secondary):
                text = normalize_sequence(edit.keySequence())
                if text in conflict_texts:
                    edit.setStyleSheet(
                        f"QLineEdit {{ border: 1px solid {COLORS['danger']}; }}"
                    )
                else:
                    edit.setStyleSheet("")
        if self._conflicts:
            lines = []
            for text, uses in self._conflicts.items():
                labels = "、".join(dict.fromkeys(label for label, _edit in uses))
                lines.append(f"{pretty_sequence(text)} 同时用于：{labels}")
            self.warning.setText("快捷键冲突：" + "；".join(lines))
        else:
            self.warning.setText("")
        self.changed.emit()

    def reset_defaults(self) -> None:
        defaults = default_bindings()
        for action in SHORTCUT_ACTIONS:
            primary, secondary = self._fields[action.id]
            values = defaults[action.id]
            for edit, index in ((primary, 0), (secondary, 1)):
                edit.blockSignals(True)
                edit.setKeySequence(
                    QKeySequence(
                        normalize_sequence(values[index] if index < len(values) else "")
                    )
                )
                edit.blockSignals(False)
        self._validate()

    def has_conflicts(self) -> bool:
        return bool(self._conflicts)

    def bindings(self) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for action in SHORTCUT_ACTIONS:
            sequences = []
            for edit in self._fields[action.id]:
                text = normalize_sequence(edit.keySequence())
                if text:
                    sequences.append(text)
            result[action.id] = sequences
        return result


class ShortcutHelpDialog(FramelessDialog):
    def __init__(self, bindings: dict[str, list[str]], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("快捷键")
        self.setModal(True)
        self.setMinimumSize(620, 600)
        self.resize(650, 760)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(12)
        bar = WindowBar(
            self,
            "快捷键",
            "可在设置里的“快捷键”页修改",
        )
        self.attach_window_bar(bar)
        root.addWidget(bar)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setFrameShape(QFrame.NoFrame)
        browser.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none;"
            f" color: {COLORS['text']}; }}"
        )
        browser.setHtml(self._build_html(bindings))
        root.addWidget(browser, 1)

        close = QPushButton("关闭")
        close.setObjectName("GhostButton")
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        root.addLayout(row)

    @staticmethod
    def _build_html(bindings: dict[str, list[str]]) -> str:
        accent = COLORS["accent"]
        text = COLORS["text"]
        muted = COLORS["text_muted"]
        parts = ["<html><body>"]
        for group in GROUPS:
            parts.append(
                f"<h3 style='color:{accent}; margin-top:14px; margin-bottom:6px;'>"
                f"{html.escape(group)}</h3>"
            )
            parts.append("<table width='100%' cellspacing='0' cellpadding='4'>")
            for action in SHORTCUT_ACTIONS:
                if action.group != group:
                    continue
                keys = format_keys(bindings.get(action.id, []))
                parts.append(
                    f"<tr><td style='color:{text};'>{html.escape(action.label)}</td>"
                    f"<td align='right' style='color:{muted};'>{html.escape(keys)}</td></tr>"
                )
            parts.append("</table>")
        parts.append(
            f"<p style='color:{muted}; margin-top:14px;'>"
            "搜索框、输入框和弹窗中不会触发这些快捷键。"
            "</p></body></html>"
        )
        return "".join(parts)
