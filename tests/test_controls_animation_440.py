from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from merodita.ui.main_window import MainWindow
from merodita.ui.theme import DEFAULT_FONT_FAMILY, apply_ui_theme
from merodita.ui.widgets import (
    NetEasePlayButton,
    NetEaseTransportButton,
    WindowControlButton,
)


def _app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    apply_ui_theme(app, DEFAULT_FONT_FAMILY, 13, "mist_blue", "modern")
    return app


def _render(widget) -> QImage:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image)
    return image


def _bbox(image: QImage) -> tuple[int, int, int, int] | None:
    points = [
        (x, y)
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 24
    ]
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def test_all_playback_buttons_use_frameless_netease_style_vector_glyphs() -> None:
    app = _app()
    play = NetEasePlayButton()
    play.show()
    app.processEvents()
    try:
        idle = _render(play)
        # Round accent button, not a rectangular frame.
        assert idle.pixelColor(0, 0).alpha() == 0
        assert idle.pixelColor(47, 0).alpha() == 0
        assert idle.pixelColor(0, 47).alpha() == 0
        assert idle.pixelColor(24, 4).alpha() > 200  # accent disc, not just outline
        box = _bbox(idle)
        assert box is not None and box[2] - box[0] >= 40 and box[3] - box[1] >= 40
        play.set_playing(True)
        app.processEvents()
        paused = _render(play)
        assert paused != idle
        assert paused.pixelColor(0, 0).alpha() == 0
        assert _bbox(paused) is not None
    finally:
        play.deleteLater()
        app.processEvents()

    for direction in ("prev", "next"):
        button = NetEaseTransportButton(direction)
        app.processEvents()
        try:
            image = _render(button)
            # No enclosing circle or square in the resting state: only the
            # crisp triangle/bar glyph is painted.
            assert image.pixelColor(0, 0).alpha() == 0
            assert image.pixelColor(37, 0).alpha() == 0
            box = _bbox(image)
            assert box is not None
            assert box[2] - box[0] < button.width() - 6
            assert box[3] - box[1] < button.height() - 6
        finally:
            button.deleteLater()
            app.processEvents()


def test_window_maximize_control_is_a_larger_crisp_vector_icon(tmp_path: Path) -> None:
    app = _app()
    button = WindowControlButton("max")
    button.show()
    app.processEvents()
    try:
        assert button.width() >= 40 and button.height() >= 34
        image = _render(button)
        box = _bbox(image)
        assert box is not None
        # The old tiny font square was noticeably smaller than this 16px
        # vector outline.
        assert box[2] - box[0] + 1 >= 16
        assert box[3] - box[1] + 1 >= 16
        assert image.pixelColor(box[0], (box[1] + box[3]) // 2).alpha() > 100
        button.set_kind("restore")
        app.processEvents()
        assert _render(button) != image
    finally:
        button.deleteLater()
        app.processEvents()


def test_main_and_immersive_transport_use_new_custom_buttons(tmp_path: Path) -> None:
    app = _app()
    from merodita.db import Repository
    from merodita.library import LibraryService
    from merodita.paths import AppPaths

    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    win = MainWindow(paths, repo, LibraryService(repo, paths))
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    app.processEvents()
    try:
        for button in (win.play_button, win.immersive_page.play_button):
            assert isinstance(button, NetEasePlayButton)
        for button in (
            win.prev_button,
            win.next_button,
            win.immersive_page.prev_button,
            win.immersive_page.next_button,
        ):
            assert isinstance(button, NetEaseTransportButton)
        assert isinstance(win.window_max_button, WindowControlButton)
        assert win.window_max_button.size().width() >= 40
        assert isinstance(win.window_min_button, WindowControlButton)
        assert isinstance(win.window_close_button, WindowControlButton)
        # Old stylesheet object names would re-introduce rectangular frames.
        assert win.play_button.objectName() == "NetEasePlayButton"
        assert win.immersive_page.play_button.objectName() == "NetEasePlayButton"
    finally:
        win._shutdown_resources()
        win.close()
        repo.close()
        app.processEvents()
