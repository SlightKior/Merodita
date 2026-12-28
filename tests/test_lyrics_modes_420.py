from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.lyrics import KAOMOJI
from merodita.paths import AppPaths
from merodita.ui import main_window as ui
from merodita.ui import lyrics_view as lyrics_view_module
from merodita.ui.lyrics_view import LyricsView
from merodita.ui.theme import DEFAULT_FONT_FAMILY, apply_ui_theme


def _app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    apply_ui_theme(app, DEFAULT_FONT_FAMILY, 13, "mist_blue", "modern")
    return app


def _add_wav(repo: Repository, path: Path, title: str, artist: str = "") -> int:
    sf.write(path, np.zeros((44100, 2), dtype=np.float32), 44100)
    track = repo.add_track(str(path), title, artist, "", 1000, 44100, 2, "wav")
    return track.id


def _wait(app: QApplication, condition, timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        app.processEvents()
        time.sleep(0.003)
        if time.monotonic() > end:
            raise TimeoutError("condition did not become true")
    app.processEvents()


def _ink(image: QImage) -> int:
    return sum(
        image.pixelColor(x, y).alpha() > 0
        for x in range(0, image.width(), 3)
        for y in range(0, image.height(), 3)
    )


def test_lyrics_modes_compact_standard_and_immersive_transport_only(
    tmp_path: Path,
) -> None:
    app = _app()
    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    first = _add_wav(repo, tmp_path / "first.wav", "第一首", "歌手")
    _add_wav(repo, tmp_path / "second.wav", "第二首", "歌手")
    (tmp_path / "first.lrc").write_text(
        "[00:01.00]第一句歌词\n[00:03.00]第二句歌词", encoding="utf-8"
    )
    win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    _wait(app, lambda: win._current_track is not None and not win._render_pending)
    try:
        win._load_track(first, autoplay=False)
        _wait(app, lambda: not win._render_pending)
        assert win._lyrics_mode == "compact"  # default for existing users
        assert not win._lyrics_visible
        QTest.mouseClick(win.album_tile.card, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win._lyrics_visible
        assert win.stage_stack.currentWidget() is win._stage_tiles
        assert win.album_stack.currentWidget() is win.lyrics_narrow
        assert win.lyrics_narrow.view.isVisible()
        assert not win.lyrics_view.isVisible()
        assert win.source_tile.isVisible() and win.target_tile.isVisible()
        assert win.lyrics_narrow.view._presentation == "compact"
        assert win.lyrics_narrow.view.width() < win.stage.width() * 0.42
        assert win.topbar.isVisible() and not win._lyrics_immersive_active
        assert _ink(win.lyrics_narrow.view.grab().toImage()) > 100

        win._lyrics_mode = "standard"
        win._sync_lyrics_presentation()
        app.processEvents()
        assert win.stage_stack.currentWidget() is win.lyrics_view
        assert win.album_stack.currentWidget() is win.album_tile
        assert win.lyrics_view.isVisible() and win.topbar.isVisible()
        assert not win.source_tile.isVisible()
        assert win.lyrics_view._presentation == "standard"

        win._lyrics_mode = "immersive"
        win._sync_lyrics_presentation()
        app.processEvents()
        assert win._lyrics_immersive_active
        assert win.content_stack.currentWidget() is win.immersive_page
        assert win.immersive_page.view.isVisible()
        assert not win.topbar.isVisible()
        assert not win.player_page.isVisible()
        assert not win.library_sidebar.isVisible()
        visible_buttons = {
            button.accessibleName()
            for button in win.immersive_page.findChildren(QPushButton)
            if button.isVisible()
        }
        assert visible_buttons == {
            "上一首",
            "播放或暂停",
            "下一首",
            "喜欢当前歌曲",
            "返回主界面",
        }
        assert win.immersive_page.view._presentation == "immersive"
        assert _ink(win.immersive_page.view.grab().toImage()) > 1000

        # Esc exits the full-window lyric view and restores the complete player.
        win.immersive_page.view.setFocus()
        QTest.keyClick(win.immersive_page.view, Qt.Key.Key_Escape)
        app.processEvents()
        assert not win._lyrics_visible
        assert not win._lyrics_immersive_active
        assert win.topbar.isVisible()
        assert win.content_stack.currentWidget() is win.player_page
        assert win.stage_stack.currentWidget() is win._stage_tiles
        assert win.album_stack.currentWidget() is win.album_tile

        # Entering again uses the remembered immersive choice.
        QTest.mouseClick(win.album_tile.card, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win._lyrics_immersive_active
        win.immersive_page.exit_button.click()
        app.processEvents()
        assert not win._lyrics_visible and win.topbar.isVisible()

        # The dedicated setting persists the selected mode and applies it live.
        win.top_settings_button.click()
        app.processEvents()
        dialog = win._embedded_pages["settings"]
        panel = dialog.lyrics_panel
        assert panel.display_mode() == "immersive"
        panel.mode_combo.setCurrentIndex(panel.mode_combo.findData("standard"))
        dialog.accept()
        app.processEvents()
        assert win._lyrics_mode == "standard"
        assert win.settings.value("lyrics/display_mode") == "standard"
        assert win.topbar.isVisible()
        QTest.mouseClick(win.album_tile.card, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.stage_stack.currentWidget() is win.lyrics_view

        win.top_settings_button.click()
        app.processEvents()
        dialog = win._embedded_pages["settings"]
        panel = dialog.lyrics_panel
        panel.mode_combo.setCurrentIndex(panel.mode_combo.findData("immersive"))
        dialog.accept()
        app.processEvents()
        assert win._lyrics_mode == "immersive"
        assert win.settings.value("lyrics/display_mode") == "immersive"
        assert win._lyrics_immersive_active
        assert win.content_stack.currentWidget() is win.immersive_page
    finally:
        win._shutdown_resources()
        win.close()
        repo.close()
        app.processEvents()


def test_wilderness_shows_only_kaomoji_and_fits_the_compact_column() -> None:
    app = _app()
    assert not hasattr(lyrics_view_module, "KAOMOJI_CATEGORIES")
    view = LyricsView(presentation="compact")
    view.resize(176, 330)
    view.set_kaomoji_dwell(700)
    view.show()
    app.processEvents()
    try:
        assert view._lines == ()
        available = view.width() - 16.0
        for text in KAOMOJI:
            font = view._fit_kaomoji_font(text, 18.0, available)
            assert QFontMetrics(font).horizontalAdvance(text) <= available
        image = view.grab().toImage()
        assert _ink(image) > 100
        # The old caption band between phrase and kaomoji is now empty:
        # render two frames that differ only by kaomoji and check the
        # animation still cycles through the supplied list.
        view._kaomoji_phase_started = time.monotonic() - 1.0
        view._on_animation_tick()
        assert view._kaomoji_to == 1
        view._kaomoji_transition_started = time.monotonic() - 1.0
        view._on_animation_tick()
        assert view._kaomoji_index == 1
    finally:
        view.stop_animation()
        view.deleteLater()
        app.processEvents()
