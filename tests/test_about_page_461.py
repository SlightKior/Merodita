from __future__ import annotations

import hashlib
import json

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from merodita import CODENAME, __version__
from merodita.paths import AppPaths
from merodita.ui import about_page
from merodita.ui.settings_dialog import SettingsDialog


@pytest.fixture
def release_server(monkeypatch):
    response = SimpleNamespace(
        status=200, download=b"", body=b'{"tag_name":"v9.10.0"}', served=Event(), ready=Event()
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            response.served.set()
            response.ready.wait(timeout=3)
            download = self.path == "/fixture/MeroditaSetup-9.10.0.exe"
            body = response.download if download else response.body
            self.send_response(response.status)
            self.send_header("Content-Type", "application/octet-stream" if download else "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setattr(
            about_page, "LATEST_RELEASE_API",
            f"http://127.0.0.1:{server.server_port}/releases/latest",
        )
        response.origin = f"http://127.0.0.1:{server.server_port}"
        try:
            yield response
        finally:
            response.ready.set()
            server.shutdown()
            thread.join()


def wait_for(condition):
    for _ in range(200):
        if condition():
            return
        QTest.qWait(10)
    pytest.fail("Timed out waiting for the Qt update check")


def test_about_tab_checks_only_on_click_and_opens_official_links(tmp_path, monkeypatch, release_server):
    app = QApplication.instance() or QApplication([])
    opened = []
    monkeypatch.setattr(
        about_page, "QDesktopServices",
        SimpleNamespace(openUrl=lambda url: opened.append(url.toString()) or True),
    )
    dialog = SettingsDialog(AppPaths(tmp_path), "Segoe UI", 13)
    page = dialog.about_page
    index = dialog.tabs.indexOf(page)
    dialog.navigation.setCurrentRow(index)
    assert dialog.tabs.tabText(index) == "关于"
    assert dialog.tabs.currentWidget() is page
    assert f"{__version__} {CODENAME}" in page.version_label.text()
    app.processEvents()
    assert not release_server.served.is_set()

    release_server.body = b'{"tag_name":"v9.10.0","html_url":"https://example.org/"}'
    page.check_button.click()
    assert not page.check_button.isEnabled()
    assert "正在" in page.status_label.text()
    wait_for(release_server.served.is_set)
    release_server.ready.set()
    wait_for(page.check_button.isEnabled)
    assert "9.10.0" in page.status_label.text()
    assert not page.release_button.isHidden()
    page.release_button.click()
    page.star_button.click()
    assert opened == [
        f"{about_page.REPOSITORY_URL}/releases/tag/v9.10.0",
        about_page.REPOSITORY_URL,
    ]


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, f'{{"tag_name":"v{__version__}"}}'.encode(), "当前已是最新正式版"),
    (200, b'{"tag_name":"v4.6.0"}', "当前版本高于"),
    (200, b'{"tag_name":"v9.0.0","prerelease":true}', "无法识别"),
    (200, b'{"tag_name":"v99.0.0-rc.1"}', "无法识别"),
    (200, b'not json', "无法识别"),
    (404, b'{}', "暂时没有"),
    (429, b'{}', "限制了查询"),
    (502, b'{}', "检查网络"),
])
def test_update_status_enables_retry_and_hides_unavailable_links(release_server, status, body, expected):
    app = QApplication.instance() or QApplication([])
    release_server.status = status
    release_server.body = body
    release_server.ready.set()
    page = about_page.AboutPage()
    page.check_button.click()
    wait_for(page.check_button.isEnabled)
    assert expected in page.status_label.text()
    assert page.release_button.isHidden()


@pytest.mark.parametrize(("tag", "expected"), [
    ("v4.7.5", "当前版本高于"),
    ("v4.7.5-fix1", "当前已是最新正式版"),
    ("v4.7.5-fix2", "发现新版本 4.7.5-fix2"),
    ("v4.7.6", "发现新版本 4.7.6"),
])
def test_update_orders_hotfixes_and_next_patch(monkeypatch, release_server, tag, expected):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(about_page, "__version__", "4.7.5-fix1")
    release_server.body = json.dumps({"tag_name": tag}).encode()
    release_server.ready.set()
    page = about_page.AboutPage()
    page.check_button.click()
    wait_for(page.check_button.isEnabled)
    assert expected in page.status_label.text()


def test_update_timeout_enables_retry(release_server, monkeypatch):
    app = QApplication.instance() or QApplication([])
    page = about_page.AboutPage()
    monkeypatch.setattr(about_page, "UPDATE_TIMEOUT_MS", 80)
    page.check_button.click()
    wait_for(page.check_button.isEnabled)
    assert "超时" in page.status_label.text()

    monkeypatch.setattr(about_page, "UPDATE_TIMEOUT_MS", 2000)
    release_server.ready.set()
    page.check_button.click()
    wait_for(page.check_button.isEnabled)
    assert "9.10.0" in page.status_label.text()

def test_update_asset_must_match_official_release_and_digest():
    name = "MeroditaSetup-9.10.0.exe"
    asset = {
        "name": name,
        "browser_download_url": f"{about_page.REPOSITORY_URL}/releases/download/v9.10.0/{name}",
        "size": 42,
        "digest": "sha256:" + "a" * 64,
    }
    assert about_page.installer_asset({"assets": [asset]}, "v9.10.0", "9.10.0").bytes == 42
    for field, value in (
        ("name", "MeroditaPortable-9.10.0.exe"),
        ("browser_download_url", "https://example.org/installer.exe"),
        ("digest", None),
        ("size", 0),
    ):
        assert about_page.installer_asset(
            {"assets": [{**asset, field: value}]}, "v9.10.0", "9.10.0"
        ) is None


@pytest.mark.parametrize("corrupt", [False, True])
def test_release_notes_confirmation_gates_install(tmp_path, monkeypatch, release_server, corrupt):
    from PySide6.QtWidgets import QPlainTextEdit, QPushButton

    app = QApplication.instance() or QApplication([])
    page = about_page.AboutPage()
    payload = b"installer-payload"
    release_server.body = json.dumps({
        "tag_name": "v9.10.0",
        "body": "本次发布说明：更流畅的侧栏。",
    }).encode()
    release_server.download = b"x" + payload[1:] if corrupt else payload
    release_server.ready.set()
    asset = about_page.InstallerAsset(
        "MeroditaSetup-9.10.0.exe",
        release_server.origin + "/fixture/MeroditaSetup-9.10.0.exe",
        len(payload),
        hashlib.sha256(payload).hexdigest(),
    )
    monkeypatch.setattr(about_page, "installed_directory", lambda: tmp_path)
    monkeypatch.setattr(about_page, "installer_asset", lambda *_: asset)
    calls = []
    def install(path, directory):
        calls.append((path.read_bytes(), directory))
        path.unlink()

    page.install_update = install
    page.show()
    try:
        if corrupt:
            page.check_button.click()
        wait_for(lambda: page._notes is not None)
        assert "更流畅的侧栏" in page._notes.findChild(QPlainTextEdit).toPlainText()
        page._notes.reject()
        assert calls == [] and page._download is None
        page.notes_button.click()
        confirm = next(button for button in page._notes.findChildren(QPushButton)
                       if button.text() == "下载并安装")
        confirm.click()
        wait_for(lambda: page._download is None)
        if corrupt:
            assert calls == [] and "校验失败" in page.status_label.text()
        else:
            assert calls == [(payload, tmp_path)]
    finally:
        page.close()
        app.processEvents()


def test_pre_update_backup_copies_committed_music_library_and_settings(tmp_path):
    import sqlite3

    from PySide6.QtCore import QSettings
    from merodita.db import Repository
    from merodita.updates import prepare_backup

    paths = AppPaths(tmp_path)
    paths.ensure()
    repo = Repository(paths.db_path)
    try:
        playlist = repo.create_playlist("升级前的歌单")
        settings = QSettings(str(paths.settings_path), QSettings.IniFormat)
        settings.setValue("ui/theme", "mist_navy")
        backup = prepare_backup(paths, repo, settings)
        with sqlite3.connect(backup / paths.db_path.name) as copied:
            assert copied.execute("SELECT name FROM playlists WHERE id = ?", (playlist.id,)).fetchone() == (
                "升级前的歌单",
            )
        saved = QSettings(str(backup / paths.settings_path.name), QSettings.IniFormat)
        assert saved.value("ui/theme") == "mist_navy"
        assert repo.list_playlists()[0].id == playlist.id
    finally:
        repo.close()
