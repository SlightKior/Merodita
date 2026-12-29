"""应用版本、GitHub 链接和手动更新查询。"""

from __future__ import annotations

import json
import re

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import APP_NAME, CODENAME, __version__

REPOSITORY_URL = "https://github.com/SlightKior/Merodita"
LATEST_RELEASE_API = "https://api.github.com/repos/SlightKior/Merodita/releases/latest"
UPDATE_TIMEOUT_MS = 10_000


class AboutPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._network: QNetworkAccessManager | None = None
        self._reply: QNetworkReply | None = None
        self._release_url: QUrl | None = None
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._cancel_timed_out_check)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 4)
        panel = QFrame()
        panel.setObjectName("Panel")
        content = QVBoxLayout(panel)
        content.setContentsMargins(18, 16, 18, 16)
        content.setSpacing(12)

        title = QLabel(APP_NAME)
        title.setObjectName("SideTitle")
        content.addWidget(title)
        self.version_label = QLabel(f"当前版本  {__version__} {CODENAME}")
        self.version_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        content.addWidget(self.version_label)

        actions = QHBoxLayout()
        self.check_button = QPushButton("检查更新")
        self.check_button.clicked.connect(self._check_for_update)
        actions.addWidget(self.check_button)
        self.star_button = QPushButton("去 GitHub 点星")
        self.star_button.setObjectName("GhostButton")
        self.star_button.clicked.connect(self._open_repository)
        actions.addWidget(self.star_button)
        actions.addStretch(1)
        content.addLayout(actions)

        self.status_label = QLabel("点击「检查更新」查询 GitHub 上的最新正式版。")
        self.status_label.setObjectName("DialogMuted")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        content.addWidget(self.status_label)

        self.release_button = QPushButton("查看新版发布页")
        self.release_button.setObjectName("GhostButton")
        self.release_button.clicked.connect(self._open_release)
        self.release_button.hide()
        content.addWidget(self.release_button, 0, Qt.AlignLeft)
        layout.addWidget(panel)
        layout.addStretch(1)

    def _check_for_update(self) -> None:
        if self._reply is not None:
            return
        if self._network is None:
            self._network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(LATEST_RELEASE_API))
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setRawHeader(b"User-Agent", f"Merodita/{__version__}".encode("ascii"))
        request.setAttribute(
            QNetworkRequest.RedirectPolicyAttribute,
            QNetworkRequest.SameOriginRedirectPolicy,
        )
        self._release_url = None
        self.release_button.hide()
        self.check_button.setEnabled(False)
        self.status_label.setText("正在从 GitHub 检查更新…")
        self._reply = self._network.get(request)
        self._reply.finished.connect(self._on_check_finished)
        self._timeout.start(UPDATE_TIMEOUT_MS)

    def _cancel_timed_out_check(self) -> None:
        if self._reply is not None:
            self._reply.abort()

    def _on_check_finished(self) -> None:
        reply = self._reply
        if reply is None:
            return
        self._reply = None
        self._timeout.stop()
        self.check_button.setEnabled(True)
        try:
            self.status_label.setText(self._release_status(reply))
        finally:
            reply.deleteLater()

    def _release_status(self, reply: QNetworkReply) -> str:
        status_code = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        if status_code in (403, 429):
            return "GitHub 暂时限制了查询，请稍后重试。"
        if status_code == 404:
            return "GitHub 上暂时没有可检查的正式版本。"
        if reply.error() == QNetworkReply.OperationCanceledError:
            return "检查更新超时，请稍后重试。"
        if reply.error() != QNetworkReply.NoError or status_code != 200:
            return "无法从 GitHub 获取版本信息，请检查网络后重试。"

        try:
            release = json.loads(bytes(reply.readAll()))
            tag = release["tag_name"]
        except (KeyError, TypeError, ValueError):
            return "无法识别 GitHub 返回的版本信息。"
        if release.get("draft") or release.get("prerelease") or not isinstance(tag, str):
            return "无法识别 GitHub 返回的正式版本。"
        match = re.fullmatch(r"v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})", tag)
        if match is None:
            return "无法识别 GitHub 返回的正式版本。"

        latest = tuple(map(int, match.groups()))
        current = tuple(map(int, __version__.split(".")))
        version = ".".join(match.groups())
        if latest > current:
            self._release_url = QUrl(f"{REPOSITORY_URL}/releases/tag/{tag}")
            self.release_button.show()
            return f"发现新版本 {version}，可前往 GitHub 查看更新内容与下载。"
        if latest < current:
            return f"当前版本高于 GitHub 已发布的正式版 {version}。"
        return "当前已是最新正式版。"

    def _open_repository(self) -> None:
        self._open_link(QUrl(REPOSITORY_URL))

    def _open_release(self) -> None:
        if self._release_url is not None:
            self._open_link(self._release_url)

    def _open_link(self, url: QUrl) -> None:
        if not QDesktopServices.openUrl(url):
            self.status_label.setText(f"无法打开浏览器，请访问 {url.toString()}。")
