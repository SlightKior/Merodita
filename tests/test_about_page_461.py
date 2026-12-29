from __future__ import annotations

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
        status=200, body=b'{"tag_name":"v9.10.0"}', served=Event(), ready=Event()
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            response.served.set()
            response.ready.wait(timeout=3)
            self.send_response(response.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response.body)))
            self.end_headers()
            try:
                self.wfile.write(response.body)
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
