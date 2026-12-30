"""应用版本与经确认的 GitHub 更新。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QDir, QTemporaryFile, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from .. import APP_NAME, CODENAME, __version__
from ..updates import installed_directory

REPOSITORY_URL = "https://github.com/SlightKior/Merodita"
LATEST_RELEASE_API = "https://api.github.com/repos/SlightKior/Merodita/releases/latest"
UPDATE_TIMEOUT_MS = 10_000
DOWNLOAD_TIMEOUT_MS = 30_000
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
MAX_METADATA_BYTES = 1024 * 1024
RELEASE_VERSION = re.compile(r"v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})(?:-fix([1-9][0-9]{0,8}))?")


def _release_version_key(version: str) -> tuple[int, ...]:
    match = RELEASE_VERSION.fullmatch(version)
    return tuple(int(part or "0") for part in match.groups()) if match else ()


@dataclass(frozen=True)
class InstallerAsset:
    name: str
    url: str
    bytes: int
    digest: str


def installer_asset(release, tag, version) -> InstallerAsset | None:
    name = f"MeroditaSetup-{version}.exe"
    url = f"{REPOSITORY_URL}/releases/download/{tag}/{name}"
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("name") != name:
            continue
        digest = asset.get("digest")
        size = asset.get("size")
        if (asset.get("browser_download_url") == url and type(size) is int
                and 0 < size <= 2 * 1024**3 and isinstance(digest, str)
                and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)):
            return InstallerAsset(name, url, size, digest[7:].lower())
    return None


class AboutPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._network: QNetworkAccessManager | None = None
        self._reply: QNetworkReply | None = None
        self._release_url: QUrl | None = None
        self._offer = None
        self._metadata = bytearray()
        self._metadata_too_large = False
        self._download = None
        self._file = None
        self._notes = None
        self.install_update = None
        self._checked_on_open = False
        self._initial_check = QTimer(self)
        self._initial_check.setSingleShot(True)
        self._initial_check.timeout.connect(self._check_first_open)
        self._download_idle = QTimer(self)
        self._download_idle.setSingleShot(True)
        self._download_idle.timeout.connect(self._download_timed_out)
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
        self.notes_button = QPushButton("查看更新内容")
        self.notes_button.clicked.connect(self._show_notes)
        self.notes_button.hide()
        content.addWidget(self.notes_button, 0, Qt.AlignLeft)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        content.addWidget(self.progress)
        self.cancel_download = QPushButton("取消下载")
        self.cancel_download.clicked.connect(self._cancel_download)
        self.cancel_download.hide()
        content.addWidget(self.cancel_download, 0, Qt.AlignLeft)
        layout.addWidget(panel)
        layout.addStretch(1)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._checked_on_open and self.install_update is not None and installed_directory() is not None:
            self._initial_check.start(0)

    def _check_first_open(self) -> None:
        if self.isVisible() and not self._checked_on_open:
            self._check_for_update()

    def _check_for_update(self) -> None:
        if self._reply is not None or self._download is not None or self._notes is not None:
            return
        self._checked_on_open = True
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
        self._offer = None
        self._metadata.clear()
        self._metadata_too_large = False
        self.release_button.hide()
        self.notes_button.hide()
        self.check_button.setEnabled(False)
        self.status_label.setText("正在从 GitHub 检查更新…")
        self._reply = self._network.get(request)
        self._reply.readyRead.connect(self._read_metadata)
        self._reply.finished.connect(self._on_check_finished)
        self._timeout.start(UPDATE_TIMEOUT_MS)

    def _read_metadata(self) -> None:
        if self._reply is not None:
            self._metadata.extend(bytes(self._reply.readAll()))
            if len(self._metadata) > MAX_METADATA_BYTES:
                self._metadata_too_large = True
                self._reply.abort()

    def _cancel_timed_out_check(self) -> None:
        if self._reply is not None:
            self._reply.abort()

    def _on_check_finished(self) -> None:
        reply = self._reply
        if reply is None:
            return
        if reply.isOpen():
            self._metadata.extend(bytes(reply.readAll()))
        self._reply = None
        self._timeout.stop()
        self.check_button.setEnabled(True)
        try:
            self.status_label.setText(self._release_status(reply))
        finally:
            reply.deleteLater()
            self._metadata.clear()
        if self._offer is not None and self.isVisible():
            self._show_notes()

    def _release_status(self, reply: QNetworkReply) -> str:
        if self._metadata_too_large or len(self._metadata) > MAX_METADATA_BYTES:
            return "GitHub 返回的版本信息过大。"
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
            release = json.loads(self._metadata)
            tag = release["tag_name"]
        except (KeyError, TypeError, ValueError):
            return "无法识别 GitHub 返回的版本信息。"
        if release.get("draft") or release.get("prerelease") or not isinstance(tag, str):
            return "无法识别 GitHub 返回的正式版本。"
        latest = _release_version_key(tag)
        if not latest:
            return "无法识别 GitHub 返回的正式版本。"

        current = _release_version_key(__version__)
        version = tag.removeprefix("v")
        if latest > current:
            self._release_url = QUrl(f"{REPOSITORY_URL}/releases/tag/{tag}")
            self.release_button.show()
            body = release.get("body")
            self._offer = (version, body if isinstance(body, str) else "", installer_asset(release, tag, version))
            self.notes_button.show()
            return f"发现新版本 {version}。请查看发布说明后选择是否安装。"
        if latest < current:
            return f"当前版本高于 GitHub 已发布的正式版 {version}。"
        return "当前已是最新正式版。"

    def _show_notes(self) -> None:
        if self._offer is None or self._notes is not None or self._download is not None:
            return
        version, body, asset = self._offer
        directory = installed_directory() if self.install_update is not None else None
        dialog = QDialog(self)
        self._notes = dialog
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle(f"Merodita {version}")
        dialog.resize(650, 480)
        layout = QVBoxLayout(dialog)
        description = QLabel(f"发现新版本 {version}")
        description.setObjectName("SideTitle")
        layout.addWidget(description)
        notes = QPlainTextEdit(body.strip() or "此版本未提供发布说明。")
        notes.setReadOnly(True)
        notes.setAccessibleName("新版发布说明")
        layout.addWidget(notes, 1)
        if directory is not None and asset is not None:
            message = "安装前会备份资料库数据库和设置。安装完成后 Merodita 会重新打开。"
        elif directory is None:
            message = "请在 GitHub 发布页下载适合当前使用方式的新版。"
        else:
            message = "此版本没有可校验的安装包，可前往 GitHub 查看发布文件。"
        label = QLabel(message)
        label.setWordWrap(True)
        layout.addWidget(label)
        buttons = QDialogButtonBox()
        later = buttons.addButton("稍后", QDialogButtonBox.RejectRole)
        later.setDefault(True)
        github = buttons.addButton("查看 GitHub 发布页", QDialogButtonBox.ActionRole)
        github.clicked.connect(self._open_release)
        if directory is not None and asset is not None:
            confirm = buttons.addButton("下载并安装", QDialogButtonBox.AcceptRole)
            confirm.setObjectName("AccentButton")
            confirm.setAutoDefault(False)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def finished(result):
            self._notes = None
            if result == QDialog.Accepted and asset is not None and directory is not None:
                self._begin_download(asset, directory)

        dialog.finished.connect(finished)
        dialog.open()

    def _begin_download(self, asset: InstallerAsset, directory: Path) -> None:
        self._file = QTemporaryFile(f"{QDir.tempPath()}/MeroditaUpdate-XXXXXX.exe", self)
        if not self._file.open():
            self._file.deleteLater()
            self._file = None
            self.status_label.setText("无法创建更新文件，请检查临时目录的写入权限。")
            return
        self._download_asset = asset
        self._install_directory = directory
        self._download_error = ""
        self._received = 0
        self._digest = hashlib.sha256()
        request = QNetworkRequest(QUrl(asset.url))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.UserVerifiedRedirectPolicy)
        request.setRawHeader(b"User-Agent", f"Merodita/{__version__}".encode("ascii"))
        self._download = self._network.get(request)
        self._download.setReadBufferSize(256 * 1024)
        self._download.redirected.connect(self._follow_download_redirect)
        self._download.readyRead.connect(self._read_download)
        self._download.finished.connect(self._download_finished)
        self._download_idle.start(DOWNLOAD_TIMEOUT_MS)
        self.check_button.setEnabled(False)
        self.notes_button.setEnabled(False)
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_download.show()
        self.status_label.setText("正在从 GitHub 下载更新…")

    def _follow_download_redirect(self, url: QUrl) -> None:
        if (url.scheme() == "https" and url.host() in DOWNLOAD_HOSTS and not url.userInfo()
                and url.port(443) == 443):
            self._download_idle.start(DOWNLOAD_TIMEOUT_MS)
            self._download.redirectAllowed.emit()
        else:
            self._download_error = "下载被重定向到非 GitHub 地址，已停止。"
            self._download.abort()

    def _read_download(self, *, finished=False) -> None:
        reply = self._download
        if reply is None or self._download_error:
            return
        if reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 200:
            reply.readAll()
            return
        data = bytes(reply.readAll())
        if not data:
            return
        self._received += len(data)
        if self._received > self._download_asset.bytes:
            self._download_error = "更新文件大小与发布信息不符。"
        elif self._file.write(data) != len(data):
            self._download_error = "无法写入更新文件，请检查可用磁盘空间。"
        else:
            self._digest.update(data)
            self.progress.setValue(self._received * 100 // self._download_asset.bytes)
            self._download_idle.start(DOWNLOAD_TIMEOUT_MS)
        if self._download_error and not finished:
            reply.abort()

    def _cancel_download(self) -> None:
        self._abort_download("已取消下载。")

    def _download_timed_out(self) -> None:
        self._abort_download("下载超时，请检查网络后重试。")

    def _abort_download(self, reason):
        if self._download is not None:
            self._download_error = reason
            self._download.abort()

    def _download_finished(self) -> None:
        reply = self._download
        self._read_download(finished=True)
        self._download = None
        self._download_idle.stop()
        self.progress.hide()
        self.cancel_download.hide()
        self.check_button.setEnabled(True)
        self.notes_button.setEnabled(True)
        path = Path(self._file.fileName())
        error = self._download_error
        if not error and (
            reply.error() != QNetworkReply.NoError
            or reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 200
        ):
            error = "下载失败，请检查网络后重试。"
        if not error and (self._received != self._download_asset.bytes
                          or self._digest.hexdigest() != self._download_asset.digest):
            error = "更新文件校验失败，请重新下载。"
        if not error and not self._file.flush():
            error = "无法保存更新文件。"
        self._file.close()
        if not error:
            try:
                self.install_update(path, self._install_directory)
            except (OSError, RuntimeError) as exc:
                error = f"无法开始安装：{exc}"
            else:
                self._file.setAutoRemove(False)
        self.status_label.setText(error or "校验完成，正在安装更新…")
        self._file.deleteLater()
        self._file = None
        reply.deleteLater()

    def _open_repository(self) -> None:
        self._open_link(QUrl(REPOSITORY_URL))

    def _open_release(self) -> None:
        if self._release_url is not None:
            self._open_link(self._release_url)

    def _open_link(self, url: QUrl) -> None:
        if not QDesktopServices.openUrl(url):
            self.status_label.setText(f"无法打开浏览器，请访问 {url.toString()}。")
