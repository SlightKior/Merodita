from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.lyrics import LyricsManager
from merodita.paths import AppPaths
from merodita.ui import main_window as ui
from merodita.ui.settings_dialog import SettingsDialog
from merodita.ui.theme import DEFAULT_FONT_FAMILY, apply_ui_theme
from merodita.ui.widgets import FavoriteHeartButton, HEART_RED, _heart_path


def _app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    apply_ui_theme(app, DEFAULT_FONT_FAMILY, 13, "mist_blue", "modern")
    return app


def _render(widget) -> QImage:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image)
    return image


def _red_pixels(image: QImage) -> int:
    return sum(
        image.pixelColor(x, y).red() > 200
        and image.pixelColor(x, y).green() < 120
        and image.pixelColor(x, y).blue() < 160
        for x in range(image.width())
        for y in range(image.height())
    )


def _wait(app: QApplication, condition, timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        app.processEvents()
        time.sleep(0.003)
        if time.monotonic() > end:
            raise TimeoutError("condition did not become true")
    app.processEvents()


def test_new_heart_shape_is_symmetric_rounded_and_has_a_clean_notch() -> None:
    _app()
    path = _heart_path(QPointF(0.0, 0.0), 20.0)
    box = path.boundingRect()
    assert abs(box.center().x()) < 0.01
    assert 19.0 <= box.width() <= 22.0
    assert 17.0 <= box.height() <= 20.0
    # Rounded lobes exist on both sides while the middle top dips into a notch.
    assert path.contains(QPointF(-6.0, -4.0))
    assert path.contains(QPointF(6.0, -4.0))
    assert not path.contains(QPointF(0.0, -8.0))
    assert path.contains(QPointF(0.0, 5.0))


def test_favorite_is_next_to_transport_and_uses_filled_red_netease_style_heart(
    tmp_path: Path,
) -> None:
    app = _app()
    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    audio = tmp_path / "song.wav"
    sf.write(audio, np.zeros((44100, 2), dtype=np.float32), 44100)
    track_id = repo.add_track(
        str(audio), "Song", "Artist", "", 1000, 44100, 2, "wav"
    ).id
    win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    _wait(app, lambda: win._current_track is not None and not win._render_pending)
    try:
        favorite = win.favorite_button
        assert isinstance(favorite, FavoriteHeartButton)
        assert win.footer.isAncestorOf(favorite)
        assert not win.library_sidebar.isAncestorOf(favorite)
        controls = win._footer_controls
        assert controls.indexOf(favorite) == controls.indexOf(win.prev_button) - 1
        assert (
            controls.indexOf(favorite)
            < controls.indexOf(win.prev_button)
            < controls.indexOf(win.play_button)
            < controls.indexOf(win.next_button)
        )
        assert not favorite.isChecked()
        before = _render(favorite)
        assert _red_pixels(before) == 0
        # The outline still contributes visible pixels in the unfilled state.
        assert any(
            before.pixelColor(x, y).alpha() > 0
            for x in range(before.width())
            for y in range(before.height())
        )

        QTest.mouseClick(favorite, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert favorite.isChecked()
        assert repo.get_track(track_id).favorite is True
        assert win._current_track.favorite is True
        assert "取消喜欢" in favorite.accessibleName()
        liked = _render(favorite)
        assert _red_pixels(liked) > 80
        # Interior is solid HEART_RED rather than the old thin text glyph.
        assert liked.pixelColor(18, 18).name().upper() == HEART_RED
        row = next(
            win.track_list.model().index(i, 0)
            for i in range(win.track_list.model().rowCount())
            if win.track_list.model().index(i, 0).data(ui.TRACK_ID_ROLE) == track_id
        )
        assert row.data(ui.TRACK_FAVORITE_ROLE) is True

        QTest.mouseClick(favorite, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert not favorite.isChecked()
        assert repo.get_track(track_id).favorite is False
        assert _red_pixels(_render(favorite)) == 0
        row = next(
            win.track_list.model().index(i, 0)
            for i in range(win.track_list.model().rowCount())
            if win.track_list.model().index(i, 0).data(ui.TRACK_ID_ROLE) == track_id
        )
        assert row.data(ui.TRACK_FAVORITE_ROLE) is False
    finally:
        win._shutdown_resources()
        win.close()
        repo.close()
        app.processEvents()


def test_lyrics_settings_viewport_and_editor_have_no_opaque_white_fill(
    tmp_path: Path,
) -> None:
    app = _app()
    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    track_path = tmp_path / "empty.flac"
    track_path.write_bytes(b"")
    track = repo.add_track(
        str(track_path), "Empty", "Artist", "", 1000, 44100, 2, "flac"
    )
    manager = LyricsManager(repo)
    dialog = SettingsDialog(
        paths,
        DEFAULT_FONT_FAMILY,
        13,
        False,
        "mist_blue",
        {},
        "exit",
        0.0,
        0.0,
        0.0,
        None,
        1,
        1,
        kaomoji_dwell_ms=3000,
        lyrics_display_mode="compact",
        lyrics_manager=manager,
        tracks=repo.list_tracks(),
        current_track_id=track.id,
    )
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.resize(900, 780)
    dialog.show()
    app.processEvents()
    try:
        dialog.tabs.setCurrentWidget(dialog.lyrics_page)
        app.processEvents()
        panel = dialog.lyrics_panel
        assert dialog.lyrics_page.viewport().objectName() == "LyricsSettingsViewport"
        assert dialog.lyrics_page.viewport().autoFillBackground() is False
        viewport = dialog.lyrics_page.viewport().grab().toImage()
        # Outside the rounded panels the scroll viewport is genuinely
        # transparent, so the theme tab background shows instead of grey or
        # white rectangular strips.
        assert viewport.pixelColor(5, 5).alpha() == 0
        assert viewport.pixelColor(viewport.width() // 2, viewport.height() // 2).alpha() > 0
        editor_viewport = panel.editor.viewport().grab().toImage()
        assert editor_viewport.pixelColor(8, editor_viewport.height() - 8).alpha() == 0
        assert panel.editor.viewport().autoFillBackground() is False
        assert panel.mode_combo.count() == 3
        assert panel.display_mode() == "compact"
    finally:
        dialog.reject()
        dialog.deleteLater()
        repo.close()
        app.processEvents()
