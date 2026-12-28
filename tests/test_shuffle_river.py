from dataclasses import replace

from PySide6.QtCore import Qt

from merodita.ui.main_window import TRACK_ID_ROLE
from merodita.ui.theme_pack import read_pack, write_pack
from merodita.ui.wallpaper import Appearance, Wallpaper
from test_cover_motion_441 import _app, _close, _pump, _wait
from test_ui_polish_341 import _window_with_tracks


def test_shuffle_display_and_playback(tmp_path):
    app, repo, win, ids = _window_with_tracks(tmp_path, 6)
    try:
        _wait(app, lambda: not win._render_pending)
        current = win._current_track.id
        win._set_left_mode("queue")
        win.play_mode_combo.setCurrentIndex(win.play_mode_combo.findData("shuffle"))
        win.listen_button.click()
        win.queue_button.click()
        panel = win.queue_panel
        _pump(app, 230)
        before = win._shuffle_order.copy()
        win._on_timeline_seek(44)
        panel.reshuffle.click()
        order = win._shuffle_order.copy()
        assert before != order and sorted(order) == sorted(ids)
        assert order[0] == current and win._playhead_ms == 44
        assert panel.isVisible() and panel.reshuffle.isVisible()
        assert [panel.rows.topLevelItem(i).data(0, Qt.UserRole) for i in range(6)] == order
        assert [win.track_list.item(i).data(TRACK_ID_ROLE) for i in range(6)] == order
        assert win._prefetch_candidates()[0].id == order[1]
        win._populate_drawer()
        drawer = win.immersive_page.drawer
        assert [drawer.item(i).data(TRACK_ID_ROLE) for i in range(6)] == order
        win._next_track()
        _wait(app, lambda: not win._render_pending)
        assert win._current_track.id == order[1]
        assert panel.rows.indexOfTopLevelItem(panel.rows.currentItem()) == 1
        win._queue_add_next(order[1])
        win._next_track()
        assert win._current_row() == 2
        assert win._queue_neighbor(1, wrap=True).id == order[2]
        win._queue_append(order[3])
        saved = win._shuffle_order.copy()
        assert saved == order[:2] + [order[1]] + order[2:] + [order[3]]
        win._shuffle_order.clear()
        win._queue_cursor = -1
        win._load_queue_state()
        assert win._shuffle_order == saved and win._current_row() == 2
        win.play_mode_combo.setCurrentIndex(win.play_mode_combo.findData("loop_list"))
        assert [track.id for track in win._queue_tracks()] == win._queue_ids
        assert not panel.reshuffle.isVisible()
    finally:
        _close(app, win, repo)


def test_river_theme_and_pause(tmp_path):
    app = _app()
    opt = Appearance(mode="river", fps=30, pause=True)
    pack = tmp_path / "river.merodita"
    write_pack(pack, {"default": opt})
    assert read_pack(pack, tmp_path)["default"] == opt
    canvas = Wallpaper()
    canvas.setAttribute(Qt.WA_DontShowOnScreen)
    canvas.resize(640, 360)
    canvas.show()
    try:
        canvas.configure(opt)
        first = canvas.grab().toImage()
        assert not canvas.clock.isActive()
        if canvas.error:
            assert not canvas.source.isNull()
            return
        canvas.playing = True
        canvas.sync()
        _pump(app, 250)
        assert canvas.clock.isActive() and canvas.river_seconds > 0
        assert canvas.grab().toImage() != first
        canvas.hide()
        assert not canvas.clock.isActive()
        canvas.configure(replace(opt, mode="theme"))
        assert canvas.river is None
    finally:
        canvas.release()
        canvas.close()
