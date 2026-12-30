"""Regression coverage for appearance editing, listening controls and media lifecycle."""
from dataclasses import replace
from pathlib import Path
import json
import zipfile

import numpy as np
import pytest

from PIL import Image
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest

from merodita.curves import CurveData
from merodita.lyrics import ResolvedLyrics, parse_lyrics
from merodita.ui.listening import spectrum_levels
from merodita.ui.theme_pack import load_profiles, read_pack, write_pack
from merodita.ui.wallpaper import Appearance, Wallpaper
from test_cover_motion_441 import _app, _close, _pump, _wait, _window


def test_appearance_defaults_validation_and_reopen(tmp_path):
    file = str(tmp_path / "settings.ini")
    settings = QSettings(file, QSettings.IniFormat)
    settings.setValue("beaute/appearance", "broken")
    assert Appearance.load(settings) == Appearance()
    options = Appearance.parse(dict(mode="invalid", zoom=900, palette="随乐", fps=-1, size=120))
    assert options == Appearance(zoom=400, palette="随乐", size=120)
    options.save(settings)
    settings.sync()
    assert Appearance.load(QSettings(file, QSettings.IniFormat)) == options


def test_wallpaper_files_pause_and_fallback(tmp_path):
    app = _app()
    surface = Wallpaper()
    surface.setAttribute(Qt.WA_DontShowOnScreen)
    surface.resize(480, 270)
    surface.show()
    try:
        path = tmp_path / "image.png"
        first = Image.new("RGB", (320, 180), "red")
        first.save(path)
        surface.configure(Appearance(mode="image", path=str(path), saturation=0, brightness=80))
        app.processEvents()
        assert not surface.clock.isActive()
        color = surface.source.pixelColor(15, 15)
        assert color.red() == color.blue() and not surface.error
        path = tmp_path / "animated.gif"
        first.save(path, save_all=True, append_images=[Image.new("RGB", (320, 180), "blue")],
                   duration=100, loop=0)
        surface.configure(Appearance(mode="movie", path=str(path)))
        _pump(app, 200)
        assert surface.clock.isActive() and surface.movie.isValid()
        surface.hide()
        assert not surface.clock.isActive()
        surface.show()
        surface.configure(Appearance(mode="image", path=str(tmp_path / "missing.jpg")))
        assert surface.error and surface.movie is None and not surface.grab().isNull()
        path.unlink()
        surface.configure(Appearance(pause=True))
        assert not surface.clock.isActive()
        surface.playing = True
        surface.sync()
        assert surface.clock.isActive()
    finally:
        surface.release()
        surface.close()


def test_professional_headphone_columns_stay_aligned(tmp_path):
    app = _app()
    win, repo, *_ = _window(tmp_path, app)
    source, target = win.source_tile, win.target_tile

    def check_rows():
        _pump(app, 60)
        for name in ("overline", "image_card", "curve_card", "title", "subtitle"):
            left, right = getattr(source, name), getattr(target, name)
            assert left.isVisible() and right.isVisible(), name
            assert left.mapTo(win, left.rect().topLeft()).y() == right.mapTo(win, right.rect().topLeft()).y(), name
            assert left.height() == right.height(), name
            assert abs(left.width() - right.width()) <= 1, name

    try:
        check_rows()
        assert source.curve_card._plot_info is None
        assert target.curve_card._plot_info is not None
        for style, size in (("modern", 16), ("classic", 13)):
            _app(style, size)
            win._sync_interface_style()
            win.resize(1280, 800)
            source.set_content(overline="源耳机", title="Studio Reference " * 10)
            target.set_content(
                overline="目标耳机", title="测试型号", subtitle="模拟目标",
                badge="A/B 原声", curve=CurveData([20, 1000, 20000], [2, 0, -3]),
            )
            check_rows()
            assert source.title.toolTip() == source.title.text()
            win._update_stage()
            check_rows()
    finally:
        _close(app, win, repo)
        _app()


def test_footer_geometry_modes_and_mute(tmp_path, monkeypatch):
    app = _app(font_size=16)
    win, repo, _, _, ids = _window(tmp_path, app, font_size=16, two_tracks=True)
    try:
        message = "尚未选择源耳机，当前播放原声"
        win._set_status(message, warning=True)
        for width in (1320, 1440, 1920):
            win.resize(width, 900)
            _pump(app, 60)
            center = win.play_button.geometry().center().x()
            assert abs(center - win.footer.rect().center().x()) <= 1
            assert win.status_label.fontMetrics().horizontalAdvance(message) <= win.status_label.width()
            assert win.time_label.geometry().bottom() < win.status_label.y()

        assert win.mode_button.kind == win.play_mode_combo.currentData() == "loop_list"
        win._queue_ids = ids
        win._current_track = repo.get_track(ids[-1])
        started = []
        monkeypatch.setattr(win, "_load_track", lambda track_id, autoplay: started.append((track_id, autoplay)))
        win._handle_track_finished()
        assert started == [(ids[0], True)]
        for mode in ("loop_one", "shuffle", "sequential", "loop_list"):
            win.mode_button.click()
            assert win.mode_button.kind == win.play_mode_combo.currentData() == mode
        win.play_mode_combo.setCurrentIndex(0)
        assert win.mode_button.kind == "sequential"
        win._handle_track_finished()
        assert len(started) == 1

        win.volume_slider.setValue(42)
        win.mute_button.click()
        page = win.immersive_page
        assert page.mute.isChecked() and page.volume.value() == 0
        page.mute.click()
        assert not win.mute_button.isChecked() and win.volume_slider.value() == 42
        win.mute_button.click()
        page.volume.setValue(25)
        assert not win.mute_button.isChecked() and win.volume_slider.value() == 25
    finally:
        _close(app, win, repo)
        _app()


def test_listening_album_lyrics_wallpaper_and_restore(tmp_path):
    app = _app()
    win, repo, _, _, ids = _window(tmp_path, app, two_tracks=True)
    try:
        path = tmp_path / "wallpaper.png"
        Image.new("RGB", (320, 180), "#65adc8").save(path)
        win.appearance = Appearance(mode="image", path=str(path))
        win._apply_appearance()
        win._on_timeline_seek(2200)
        win.listen_button.click()
        view = win.listening_view
        _wait(app, lambda: win._page_transition.isHidden(), 2)
        assert view.isVisible() and view._current_index == 1
        assert not win.library_sidebar.isVisible() and not win.sidebar_holder.isVisible()
        assert win.settings.value("beaute/listening", type=bool)
        assert not win.wallpaper.error and view.shared_background
        # Sample the composited window against the solid wallpaper after its veil.
        point = view.mapTo(win, view.rect().center() / 10)
        frame = win.grab().toImage()
        assert frame.pixelColor(point * frame.devicePixelRatio()) == win.wallpaper.frame.pixelColor(1, 1)
        for width in (1320, 1920):
            win.resize(width, 800)
            _pump(app, 60)
            artwork, lyrics = view._content_geometry()
            assert artwork.right() < lyrics.left()
            assert artwork.width() == artwork.height()
            assert artwork.center().x() < view.width() / 2 < lyrics.center().x()
        QTest.mouseClick(view, Qt.LeftButton, pos=artwork.center().toPoint())
        assert win._sidebar_transition.isVisible()
        _wait(app, lambda: not win._sidebar_transition.isVisible(), 2)
        assert win.library_sidebar.isVisible()
        assert win._playhead_ms == 2200
        assert view._content_geometry()[0].right() < view._content_geometry()[1].left()
        win.listening_library_button.click()
        _wait(app, lambda: not win._sidebar_transition.isVisible(), 2)
        line = dict(view._hit_lines)[2]
        QTest.mouseClick(view, Qt.LeftButton, pos=line.center().toPoint())
        assert win._playhead_ms == 3500
        win._load_track(ids[1], autoplay=False)
        _wait(app, lambda: not win._render_pending, 20)
        assert view._track_id == ids[1] and view._title == "测试歌曲2"
        win._show_page("plugins")
        assert not view.isVisible() and win.wallpaper.suspended
        win._show_page("player")
        assert view.isVisible() and not win.wallpaper.suspended
        _wait(app, lambda: not win._page_transition.isVisible(), 2)
        _app("classic", 16)
        win._sync_interface_style()
        win._apply_appearance()
        _pump(app, 100)
        point = view.mapTo(win, view.rect().center() / 10)
        frame = win.grab().toImage()
        assert frame.pixelColor(point * frame.devicePixelRatio()) == win.wallpaper.frame.pixelColor(1, 1)
        QTest.keyClick(view, Qt.Key_Escape)
        assert win.library_sidebar.isVisible() and win.sidebar_holder.isVisible()
        assert win.album_tile.isVisible() and not view._timer.isActive()
    finally:
        _close(app, win, repo)
        _app()


def test_right_sidebar_and_center_animate_together_and_reverse(tmp_path):
    app = _app()
    win, repo, *_ = _window(tmp_path, app)
    try:
        win._set_sidebar_visible(False, animate=False, persist=False)
        _pump(app, 35)
        wide = win.stage.width()
        win.sidebar_toggle_button.click()
        layer = win._sidebar_transition
        _wait(app, lambda: layer.animation.currentValue() is not None
              and 0.1 < layer.animation.currentValue() < 0.9, 2)
        assert layer.isVisible()
        position = layer.animation.currentValue()
        painted = layer.center_rect(position)
        closed, opened = layer.ends
        assert opened.width() < painted.width() < closed.width()
        assert painted.x() == closed.x()

        win.sidebar_toggle_button.click()
        assert layer.center_rect(layer.animation.currentValue()) == painted
        _wait(app, lambda: not win._sidebar_transition.isVisible(), 2)
        assert win.sidebar_holder.isHidden() and win.stage.width() == wide

        win.sidebar_toggle_button.click()
        _wait(app, lambda: not win._sidebar_transition.isVisible(), 2)
        assert win.sidebar_holder.isVisible() and win.stage.width() < wide

        win._motion_preferences = replace(win._motion_preferences, enabled=False)
        win._apply_motion_preferences()
        win.sidebar_toggle_button.click()
        assert win.sidebar_holder.isHidden() and win._sidebar_transition.isHidden()
    finally:
        _close(app, win, repo)
        _app()


def test_listening_missing_art_and_plain_lyrics(tmp_path):
    app = _app()
    win, repo, *_ = _window(tmp_path, app, with_cover=False, with_lyrics=False)
    try:
        win.listen_button.click()
        view = win.listening_view
        assert view._cover is None and not view._lines
        assert not view.grab().isNull()
        raw = "第一行\n第二行\n第三行"
        view.set_content(ResolvedLyrics(raw=raw, document=parse_lyrics(raw)), track_id=42)
        _pump(app, 450)
        assert view._lines and not view._timed
        assert view._content_alpha == 1 and not view._timer.isActive()
    finally:
        _close(app, win, repo)


def test_listening_and_wallpaper_editor(tmp_path, monkeypatch):
    app = _app()
    win, repo, _, paths, ids = _window(tmp_path, app, two_tracks=True)
    try:
        win.listen_button.click()
        assert win.listening_progress.isVisible() and not win.source_tile.isVisible()
        win.listen_button.click()
        assert win.source_tile.isVisible() and win.timeline.isVisible()
        win._lyrics_mode = "immersive"
        win._lyrics_visible = True
        win._sync_lyrics_presentation()
        page = win.immersive_page
        page.queue.click()
        _pump(app, 250)
        assert page.drawer.isVisible() and page.drawer.count() == len(win._queue_tracks())
        page.queue.click()
        assert not page.drawer.isVisible()
        page.favorite.click()
        assert win.favorite_button.isChecked() == repo.get_track(ids[0]).favorite
        page.volume.setValue(34)
        assert win.volume_slider.value() == 34
        page.mute.click()
        assert page.volume.value() == 0 and win._muted
        page.mute.click()
        assert page.volume.value() == 34 and not win._muted
        page.settings.click()
        dialog = win._embedded_pages["settings"]
        editor = dialog.appearance_page
        assert dialog.tabs.currentWidget() is editor
        editor.change("palette", "落日")
        dialog.reject()
        assert win.appearance == Appearance()
        page.settings.click()
        dialog = win._embedded_pages["settings"]
        editor = dialog.appearance_page
        editor.change("palette", "极光")
        editor.change("motion", "lively")
        preset = str(tmp_path / "example.json")
        from merodita.ui.appearance_editor import QFileDialog
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (preset, ""))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (preset, ""))
        editor.save_preset()
        assert Path(preset).is_file()
        editor.set_options(Appearance())
        editor.load_preset()
        dialog.accept()
        assert win.appearance == replace(Appearance(), palette="极光", motion="lively")
        assert page.view.motion_style == "lively"
        assert Appearance.load(win.settings) == win.appearance
        assert page.view.return_button.x() < 50
        assert page.play_button.height() == 68
        QTest.mouseClick(page.progress, Qt.LeftButton, pos=page.progress.rect().center())
        assert abs(win._playhead_ms - 4000) < 80
    finally:
        _close(app, win, repo)

def test_spectrum_tracks_frequency_and_preserves_stereo():
    time = np.arange(4096) / 48000
    peaks = []
    for hz in (125, 1000, 8000):
        tone = np.sin(2 * np.pi * time * hz)
        stereo = np.column_stack((tone, -tone))
        stereo.setflags(write=False)
        levels = spectrum_levels(stereo, 48000, 43)
        assert 0.9 < levels.max() <= 1
        peaks.append(levels.argmax())
    assert peaks[0] < peaks[1] < peaks[2]
    assert not spectrum_levels(np.zeros((5, 2)), 44100, 0).any()


def test_theme_pack_moves_media_and_validates_names(tmp_path):
    source = tmp_path / "壁纸.png"
    Image.new("RGB", (120, 60), "red").save(source)
    pack = tmp_path / "scene.merodita"
    media = Appearance(mode="image", path=str(source))
    write_pack(pack, {"default": Appearance(), "player": media, "listening": replace(media, zoom=200)})
    original = pack.read_bytes()
    assert source.name.encode() not in original
    source.unlink()
    with pytest.raises(OSError):
        write_pack(pack, {"default": media})
    assert pack.read_bytes() == original
    folder = tmp_path / "destination"
    folder.mkdir()
    profiles = read_pack(pack, folder)
    assert profiles["player"].path == profiles["listening"].path
    assert profiles["listening"].zoom == 200 and len(list(folder.iterdir())) == 1
    with zipfile.ZipFile(pack, "w") as archive:
        data = {"version": 1, "pages": {"default": {"mode": "image", "path": "../outside.png"}}}
        archive.writestr("theme.json", json.dumps(data))
        archive.writestr("../outside.png", b"invalid")
    with pytest.raises(ValueError):
        read_pack(pack, folder)
    assert not (tmp_path / "outside.png").exists()


def test_page_profiles_pack_apply_cancel_and_switch(tmp_path, monkeypatch):
    from merodita.ui.appearance_editor import QFileDialog
    app = _app()
    win, repo, _, paths, _ = _window(tmp_path, app)
    source = tmp_path / "art.png"
    Image.new("RGB", (180, 90), "#136592").save(source)
    pack = tmp_path / "sample.merodita"
    media = Appearance(mode="image", path=str(source), spectrum=True, motion="lively")
    write_pack(pack, {"default": Appearance(), "listening": media, "immersive": replace(media, zoom=110),
                      "plugins": Appearance(mode="flow", palette="极光")})
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(pack), ""))
    try:
        for apply in (False, True):
            win.top_settings_button.click()
            dialog = win._embedded_pages["settings"]
            editor = dialog.appearance_page
            dialog.tabs.setCurrentWidget(editor)
            editor.import_pack()
            editor.scope.setCurrentIndex(editor.scope.findData("listening"))
            assert not editor.inherit.isChecked()
            assert editor.preview.lyrics.property("presentation") == "listening"
            local = Path(editor.options.path)
            assert local.is_file() and local.is_relative_to(paths.root)
            if not apply:
                dialog.reject()
                assert not local.exists()
                assert load_profiles(win.settings) == {"default": Appearance()}
            else:
                dialog.accept()
        assert local.is_file()
        assert load_profiles(QSettings(str(paths.settings_path), QSettings.IniFormat))["listening"].spectrum
        win.listen_button.click()
        _pump(app, 100)
        assert win.wallpaper.options.path == str(local)
        assert win.listening_view.motion_style == "lively"
        assert win.listening_progress.levels is not None
        win.listen_button.click()
        assert win.wallpaper.options == Appearance()
        win._lyrics_mode = "immersive"
        win._toggle_lyrics_view()
        assert win.wallpaper.options.zoom == 110
        win._show_album_from_lyrics()
        assert win.wallpaper.options == Appearance()
        win.top_plugins_button.click()
        assert win.wallpaper.options.palette == "极光" and not win.wallpaper.suspended
        win.top_settings_button.click()
        dialog = win._embedded_pages["settings"]
        editor = dialog.appearance_page
        editor.scope.setCurrentIndex(editor.scope.findData("listening"))
        editor.inherit.click()
        dialog.accept()
        win.listen_button.click()
        assert win.wallpaper.options == Appearance()
    finally:
        _close(app, win, repo)


def test_listening_queue_toggle_and_select(tmp_path, monkeypatch):
    app = _app()
    win, repo, _, _, ids = _window(tmp_path, app, two_tracks=True)
    try:
        assert not win.queue_button.isVisible()
        win.listen_button.click()
        _pump(app, 250)
        assert win.queue_button.isVisible()
        assert 0 < win.queue_button.x() - win.mode_button.geometry().right() <= 12
        assert abs(win.play_button.geometry().center().x() - win.footer.rect().center().x()) <= 1
        win.queue_button.click()
        panel = win.queue_panel
        _pump(app, 220)
        assert panel.isVisible() and panel.rows.model().rowCount() == 2
        assert panel.rows.currentIndex().data(Qt.UserRole) == ids[0]
        QTest.keyClick(panel.rows, Qt.Key_Escape)
        _wait(app, lambda: not panel.isVisible(), 2)
        win.queue_button.click()
        win.queue_button.click()
        _wait(app, lambda: not panel.isVisible(), 2)
        calls = []
        monkeypatch.setattr(win, "_load_track", lambda tid, autoplay: calls.append((tid, autoplay)))
        win.queue_button.click()
        row = panel.rows.model().index(win._queue_ids.index(ids[1]), 0)
        QTest.mouseClick(panel.rows.viewport(), Qt.LeftButton, pos=panel.rows.visualRect(row).center())
        assert calls == [(ids[1], True)]
        _wait(app, lambda: not panel.isVisible(), 2)
        win.queue_button.click()
        win.listen_button.click()
        assert not panel.isVisible() and not win.queue_button.isVisible()
    finally:
        _close(app, win, repo)


def test_shuffle_prefetch_first_visit_and_wrap(tmp_path, monkeypatch):
    app = _app()
    win, repo, _, _, ids = _window(tmp_path, app, two_tracks=True)
    try:
        # Use the track actually loaded by startup, then add an unvisited song.
        win._current_track = repo.get_track(win._latest_render_key[0])
        current = win._current_track.id
        new_path = tmp_path / "unplayed.wav"
        new_path.write_bytes(Path(win._current_track.path).read_bytes())
        new = repo.add_track(str(new_path), "新歌", "", "", 8000, 44100, 2, "wav")
        win._all_tracks = repo.list_tracks()
        win._prefetch_previous = win._prefetch_next = 0
        win._schedule_prefetch()
        win._prefetch_cache.clear()
        win.play_mode_combo.setCurrentIndex(win.play_mode_combo.findData("shuffle"))
        win._queue_add_next(new.id)
        assert not win._prefetch_tasks
        win._prefetch_next = 1
        win._schedule_prefetch()
        assert win._queue_neighbor(1, wrap=True).id == new.id
        _wait(app, lambda: any(key[0] == new.id for key in win._prefetch_cache))
        assert repo.get_scene(new.id) is None
        ready = next(value for key, value in win._prefetch_cache.items() if key[0] == new.id)
        win.next_button.click()
        _wait(app, lambda: not win._render_pending)
        assert win._current_result.processed is ready.processed
        win._shuffle_order = [current, next(tid for tid in ids if tid != current), new.id]
        win._schedule_prefetch()
        _wait(app, lambda: any(key[0] == current for key in win._prefetch_cache))
        ready = next(value for key, value in win._prefetch_cache.items() if key[0] == current)
        monkeypatch.setattr(win.player, "play", lambda: None)
        win._handle_track_finished()
        _wait(app, lambda: not win._render_pending)
        assert win._current_track.id == current and win._current_result.processed is ready.processed
    finally:
        _close(app, win, repo)
