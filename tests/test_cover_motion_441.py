from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QPoint, QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.paths import AppPaths
from merodita.ui import main_window as ui
from merodita.ui.cover_motion import (
    COMPACT_MS,
    COMPACT_RISE_PX,
    COMPACT_SHRINK,
    CoverMotionOverlay,
    IMMERSIVE_ENTER_MS,
    IMMERSIVE_EXIT_MS,
    LYRICS_DELAY_MS,
    LYRICS_RISE_MS,
    LYRICS_RISE_PX,
    OLD_CONTENT_FADE_MS,
    STANDARD_ENTER_MS,
    STANDARD_EXIT_MS,
    full_duration_ms,
    motion_channels,
)
from merodita.ui.theme import DEFAULT_FONT_FAMILY, apply_ui_theme


def _app(style: str = "modern", font_size: int = 13) -> QApplication:
    app = QApplication.instance() or QApplication([])
    apply_ui_theme(app, DEFAULT_FONT_FAMILY, font_size, "mist_blue", style)
    return app


def _pump(app: QApplication, milliseconds: float) -> None:
    end = time.monotonic() + milliseconds / 1000.0
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.003)
    app.processEvents()


def _wait(app: QApplication, condition, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        app.processEvents()
        time.sleep(0.003)
        if time.monotonic() > end:
            raise TimeoutError("condition did not become true")
    app.processEvents()


def _cover(path: Path) -> Path:
    pixmap = QPixmap(480, 480)
    gradient = QLinearGradient(0, 0, 480, 480)
    gradient.setColorAt(0.0, QColor("#FF9A52"))
    gradient.setColorAt(0.5, QColor("#E04E72"))
    gradient.setColorAt(1.0, QColor("#933A8C"))
    painter = QPainter(pixmap)
    painter.fillRect(QRectF(0, 0, 480, 480), gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#FFD27A"))
    painter.drawEllipse(QPointF(140, 130), 55, 55)
    painter.end()
    assert pixmap.save(str(path))
    return path


def _window(
    tmp_path: Path,
    app: QApplication,
    *,
    name: str = "profile",
    two_tracks: bool = False,
    with_cover: bool = True,
    with_lyrics: bool = True,
    style: str = "modern",
    font_size: int = 13,
):
    paths = AppPaths(tmp_path / name)
    paths.ensure()
    settings = QSettings(str(paths.settings_path), QSettings.Format.IniFormat)
    settings.setValue("ui/style", style)
    settings.setValue("ui/font_size", int(font_size))
    settings.sync()
    _app(style, font_size)
    sr = 44100
    samples = np.zeros((sr * 8, 2), dtype=np.float32)
    repo = Repository(paths.db_path)
    ids = []
    for index in range(2 if two_tracks else 1):
        audio = tmp_path / f"{name}_{index}.wav"
        sf.write(audio, samples, sr)
        track = repo.add_track(str(audio), f"测试歌曲{index + 1}", "歌手", "", 8000, sr, 2, "wav")
        if with_lyrics:
            audio.with_suffix(".lrc").write_text(
                "[00:00.50]第一句\n[00:02.00]第二句\n[00:03.50]第三句\n[00:05.00]第四句",
                encoding="utf-8",
            )
        ids.append(track.id)
    library = LibraryService(repo, paths)
    if with_cover:
        for index, track_id in enumerate(ids):
            library.set_track_cover_from_file(track_id, _cover(tmp_path / f"{name}_cover{index}.png"))
    win = ui.MainWindow(paths, repo, library)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    _wait(app, lambda: win._current_track is not None and not win._render_pending, 20.0)
    win.resize(1440, 900)
    _pump(app, 120)
    if not with_cover:
        win._default_cover_path = None
    win._current_track = repo.get_track(ids[0])
    win._update_stage()
    win._reload_lyrics()
    _pump(app, 80)
    return win, repo, library, paths, ids


def _close(app: QApplication, win, repo) -> None:
    win._shutdown_resources()
    win.close()
    repo.close()
    app.processEvents()


def _click_album(win) -> None:
    rect = win.album_tile.card._card_rect()
    QTest.mouseClick(
        win.album_tile.card,
        Qt.MouseButton.LeftButton,
        pos=QPoint(int(rect.center().x()), int(rect.center().y())),
    )


def _view(win, mode: str):
    return {
        "compact": win.lyrics_narrow.view,
        "standard": win.lyrics_view,
        "immersive": win.immersive_page.view,
    }[mode]


def _return_click(win, mode: str) -> None:
    QTest.mouseClick(_view(win, mode).return_button, Qt.MouseButton.LeftButton)


def _escape(win, mode: str) -> None:
    view = _view(win, mode)
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Escape)


def _settled(win, app, timeout: float = 4.0) -> None:
    _wait(app, lambda: not win._cover_motion.active and not win._cover_motion.isVisible(), timeout)


def test_motion_schedule_contract_is_bidirectional_and_eased() -> None:
    assert (STANDARD_ENTER_MS, STANDARD_EXIT_MS, IMMERSIVE_ENTER_MS, IMMERSIVE_EXIT_MS) == (420, 360, 420, 360)
    assert full_duration_ms("compact", 1) == full_duration_ms("compact", 0) == COMPACT_MS == 320
    standard0 = motion_channels("standard", 0.0)
    assert standard0.album_alpha == 1.0 and standard0.cover == 0.0
    assert standard0.background_alpha == 0.0 and standard0.foreground_alpha == 0.0
    assert standard0.foreground_offset == LYRICS_RISE_PX and standard0.sheen == 0.0
    standard1 = motion_channels("standard", 1.0)
    assert standard1.cover == 1.0 and standard1.album_alpha == 0.0
    assert standard1.background_alpha == 1.0 and standard1.foreground_alpha == 1.0
    assert standard1.foreground_offset == 0.0 and standard1.sheen == 0.0
    # Old content is gone at ~180 ms; background completes at ~360 ms.
    assert motion_channels("standard", OLD_CONTENT_FADE_MS / 420.0).album_alpha == 0.0
    assert motion_channels("standard", 0.5).album_alpha == 0.0
    assert motion_channels("standard", (OLD_CONTENT_FADE_MS - 30) / 420.0).album_alpha > 0.0
    assert 0.85 < motion_channels("standard", 0.5).background_alpha < 1.0
    assert motion_channels("standard", (OLD_CONTENT_FADE_MS + 10) / 420.0).album_alpha == 0.0
    assert motion_channels("standard", 360.0 / 420.0).background_alpha == 1.0
    # Lyrics wait ~80 ms, then float 16 logical px up over ~320 ms.
    assert motion_channels("standard", (LYRICS_DELAY_MS - 1) / 420.0).foreground_alpha == 0.0
    mid_lyrics = motion_channels("standard", 0.5)
    assert 0.0 < mid_lyrics.foreground_alpha < 1.0
    assert 0.0 < mid_lyrics.foreground_offset < LYRICS_RISE_PX
    assert motion_channels("standard", (LYRICS_DELAY_MS + LYRICS_RISE_MS) / 420.0).foreground_alpha == 1.0
    assert motion_channels("standard", (LYRICS_DELAY_MS + LYRICS_RISE_MS) / 420.0).foreground_offset == 0.0
    # The same canonical phase is used when returning, so the frame is continuous.
    for mode in ("standard", "immersive", "compact"):
        for index in range(101):
            phase = index / 100.0
            before = motion_channels(mode, phase)
            assert before == motion_channels(mode, phase)
            assert 0.0 <= before.album_alpha <= 1.0
            assert 0.0 <= before.foreground_offset <= LYRICS_RISE_PX
            assert 0.0 <= before.sheen <= 1.0
    # Compact: 320 ms both ways, cover shrinks to 96% and fades, lyrics rise 12 px.
    compact0 = motion_channels("compact", 0.0)
    compact1 = motion_channels("compact", 1.0)
    assert compact0.cover_scale == 1.0 and compact0.album_alpha == 1.0
    assert compact1.cover_scale == 1.0 - COMPACT_SHRINK == 0.96
    assert compact1.album_alpha == 0.0 and compact1.foreground_alpha == 1.0
    assert compact0.foreground_offset == COMPACT_RISE_PX == 12.0
    mid_compact = motion_channels("compact", 0.5)
    assert 0.96 < mid_compact.cover_scale < 1.0
    assert 0.0 < mid_compact.foreground_alpha < 1.0
    assert 0.0 < mid_compact.foreground_offset < 12.0
    assert mid_compact.sheen > 0.9


def test_real_click_cover_and_return_arrow_or_escape_in_three_modes(tmp_path: Path) -> None:
    app = _app()
    win, repo, _library, _paths, _ids = _window(tmp_path, app)
    try:
        overlays = [w for w in win.findChildren(QWidget) if w.objectName() == "CoverMotionOverlay"]
        assert len(overlays) == 1 and isinstance(overlays[0], CoverMotionOverlay)
        overlay = overlays[0]
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert not overlay.isVisible()
        for index, mode in enumerate(("compact", "standard", "immersive")):
            win._lyrics_mode = mode
            win._sync_lyrics_presentation()
            _pump(app, 50)
            assert not win._lyrics_visible and not overlay.isVisible()
            _click_album(win)
            assert win._cover_motion.active and win._cover_motion.target_endpoint == 1
            assert overlay.isVisible() and win._lyrics_visible
            if mode == "compact":
                assert win.album_stack.currentWidget() is win.lyrics_narrow
                assert win.stage_stack.currentWidget() is win._stage_tiles
            elif mode == "standard":
                assert win.stage_stack.currentWidget() is win.lyrics_view
                assert win.album_stack.currentWidget() is win.album_tile
            else:
                assert win.content_stack.currentWidget() is win.immersive_page
                assert win._lyrics_immersive_active and not win.topbar.isVisible()
            _wait(app, lambda: win._cover_motion.progress() >= 0.28, 2.0)
            before = win._cover_motion.debug_state()
            assert before["active"] and before["overlay_visible"]
            # Real second gesture: alternate arrow clicks and Esc across modes.
            if (index + 1) % 2:
                _return_click(win, mode)
            else:
                _escape(win, mode)
            after = win._cover_motion.debug_state()
            assert not win._lyrics_visible and win._cover_motion.active
            assert after["target"] == 0
            assert abs(after["phase"] - before["phase"]) <= 0.08  # interrupted, not restarted
            _settled(win, app)
            assert not overlay.isVisible() and not win._cover_motion.active
            assert win.stage_stack.currentWidget() is win._stage_tiles
            assert win.album_stack.currentWidget() is win.album_tile
            assert win.content_stack.currentWidget() is win.player_page
            assert win.topbar.isVisible()
            assert len([w for w in win.findChildren(QWidget) if w.objectName() == "CoverMotionOverlay"]) == 1
        assert win._cover_motion._last_plan is not None
        assert win._cover_motion.debug_state()["overlay_visible"] is False
    finally:
        _close(app, win, repo)


def test_endpoint_geometry_matches_the_static_target_within_one_pixel(tmp_path: Path) -> None:
    app = _app()
    win, repo, _library, _paths, _ids = _window(tmp_path, app)
    try:
        for mode in ("standard", "immersive", "compact"):
            win._lyrics_mode = mode
            win._sync_lyrics_presentation()
            _pump(app, 40)
            # Expected source geometry is measured in the real settled album
            # layout before the switch (immersive hides the top bar afterwards).
            card = win.album_tile.card
            info = card.cover_artwork_rect()
            assert info is not None
            local_rect, source_radius = info
            card_origin = card.mapTo(win, QPoint(0, 0))
            expected_from = local_rect.translated(card_origin.x(), card_origin.y())
            _click_album(win)
            # The overlay's start geometry is the real card artwork rectangle.
            plan = win._cover_motion.plan
            assert plan is not None and plan.mode == mode
            assert (plan.cover_from.x(), plan.cover_from.y()) == (expected_from.x(), expected_from.y())
            assert abs(plan.cover_from.width() - expected_from.width()) < 0.01
            assert plan.cover_from_radius == source_radius
            _settled(win, app)
            if mode == "compact":
                assert win.lyrics_narrow.view.isVisible()
                assert plan.cover_to is None
                assert win.lyrics_narrow.view._presentation == "compact"
                assert motion_channels("compact", 1.0).cover_scale == 0.96
            else:
                view = win.lyrics_view if mode == "standard" else win.immersive_page.view
                art, _content = view._content_geometry()
                origin = view.mapTo(win, QPoint(0, 0))
                target = art.translated(origin.x(), origin.y())
                assert plan.cover_to is not None
                assert abs(plan.cover_to.x() - target.x()) <= 1.0
                assert abs(plan.cover_to.y() - target.y()) <= 1.0
                assert abs(plan.cover_to.width() - target.width()) <= 1.0
                assert abs(plan.cover_to.height() - target.height()) <= 1.0
                assert plan.cover_to_radius == view.transition_artwork_radius() == 12.0
                # The static terminal target still exposes the same geometry.
                assert view.transition_artwork_rect() is not None
                assert view.isVisible() and win.topbar.isVisible() == (mode == "standard")
            # Exit and verify exact return to the album-side target.
            if mode == "standard":
                _return_click(win, mode)
            elif mode == "immersive":
                _escape(win, mode)
            else:
                _return_click(win, mode)
            _settled(win, app)
            assert win.stage_stack.currentWidget() is win._stage_tiles
            assert win.album_stack.currentWidget() is win.album_tile
            assert win.content_stack.currentWidget() is win.player_page
            assert win.album_tile.card.cover_artwork_rect() == info
    finally:
        _close(app, win, repo)


def test_reverse_at_quarter_half_three_quarter_and_thirty_rapid_operations(tmp_path: Path) -> None:
    app = _app()
    win, repo, _library, _paths, _ids = _window(tmp_path, app)
    try:
        win._lyrics_mode = "standard"
        win._sync_lyrics_presentation()
        _pump(app, 40)
        for fraction in (0.25, 0.50, 0.75):
            _click_album(win)
            _wait(app, lambda: win._cover_motion.progress() >= fraction, 2.0)
            before = win._cover_motion.debug_state()
            overlay = win._cover_motion
            # Same stack frame as the UI signal handlers call this from.
            win._show_album_from_lyrics()
            after = win._cover_motion.debug_state()
            assert overlay.active and after["target"] == 0
            assert abs(after["phase"] - before["phase"]) <= 0.025
            cover_before = before["cover_rect"]
            cover_after = after["cover_rect"]
            assert cover_before is not None and cover_after is not None
            drift = max(abs(a - b) for a, b in zip(cover_before, cover_after))
            assert drift <= 10.0
            # Reversing again in the other direction also starts from this phase.
            win._toggle_lyrics_view()
            again = win._cover_motion.debug_state()
            assert again["target"] == 1
            assert abs(again["phase"] - after["phase"]) <= 0.025
            # Let this small return-to-entry leg finish; then park on the album.
            _wait(app, lambda: not win._cover_motion.active, 3.0)
            assert win._lyrics_visible
            win._show_album_from_lyrics()
            _settled(win, app)
            assert not win._lyrics_visible and not overlay.isVisible()

        # 30 quick direction changes while already entering: even count leaves lyrics.
        _click_album(win)
        _wait(app, lambda: win._cover_motion.active, 1.0)
        for index in range(30):
            if index % 2 == 0:
                win._show_album_from_lyrics()
            else:
                win._toggle_lyrics_view()
            app.processEvents()
        # Last operation (index 29) was an enter again, so the final target is lyrics.
        assert win._cover_motion.target_endpoint == 1
        assert win._lyrics_visible
        _settled(win, app)
        assert not win._cover_motion.active and not win._cover_motion.isVisible()
        assert win.stage_stack.currentWidget() is win.lyrics_view
        assert win.lyrics_view.isVisible()
        assert win.album_stack.currentWidget() is win.album_tile
        assert win.content_stack.currentWidget() is win.player_page
        assert not win._lyrics_immersive_active
        # An odd length burst back toward the album must end there with no residue.
        for index in range(29):
            if index % 2 == 0:
                win._show_album_from_lyrics()
            else:
                win._toggle_lyrics_view()
            app.processEvents()
        assert win._cover_motion.target_endpoint == 0 and not win._lyrics_visible
        _settled(win, app)
        assert not win._cover_motion.isVisible()
        assert win.stage_stack.currentWidget() is win._stage_tiles
        assert win.album_stack.currentWidget() is win.album_tile
        assert len([w for w in win.findChildren(QWidget) if w.objectName() == "CoverMotionOverlay"]) == 1
    finally:
        _close(app, win, repo)


def test_mode_change_resize_track_switch_and_close_interrupt_safely(tmp_path: Path) -> None:
    app = _app()
    win, repo, _library, _paths, ids = _window(tmp_path, app, name="interrupt", two_tracks=True)
    try:
        win._lyrics_mode = "standard"
        win._sync_lyrics_presentation()
        _click_album(win)
        _wait(app, lambda: win._cover_motion.progress() >= 0.20, 2.0)
        assert win._cover_motion.active
        # Settings apply / direct presentation sync while a transition is in flight.
        win._lyrics_mode = "immersive"
        win._sync_lyrics_presentation()
        app.processEvents()
        assert not win._cover_motion.active and not win._cover_motion.isVisible()
        assert win._lyrics_immersive_active
        assert win.content_stack.currentWidget() is win.immersive_page
        # Park on album, then resize while entering compact.
        win._show_album_from_lyrics()
        _settled(win, app)
        win._lyrics_mode = "compact"
        win._sync_lyrics_presentation()
        _pump(app, 40)
        _click_album(win)
        _wait(app, lambda: win._cover_motion.progress() >= 0.20, 2.0)
        assert win._cover_motion.active
        win.resize(1360, 860)
        app.processEvents()
        _pump(app, 30)
        assert not win._cover_motion.active and not win._cover_motion.isVisible()
        assert win.lyrics_narrow.isVisible() and win._lyrics_visible
        assert win.size().width() == 1360 and win.size().height() == 860
        # Resize back; switch track while the next enter is mid-flight.
        win.resize(1440, 900)
        _pump(app, 50)
        win._show_album_from_lyrics()
        _settled(win, app)
        _click_album(win)
        _wait(app, lambda: win._cover_motion.progress() >= 0.20, 2.0)
        assert win._cover_motion.active
        win._load_track(ids[1], autoplay=False)
        assert not win._cover_motion.active and not win._cover_motion.isVisible()
        _wait(app, lambda: win._current_track is not None and win._current_track.id == ids[1] and not win._render_pending, 20.0)
        assert win.lyrics_narrow.view._title == "测试歌曲2"
        assert win._lyrics_visible and win.lyrics_narrow.isVisible()
        assert not win._cover_motion.isVisible()
        # Closing in the middle of an enter must stop its timer and hide the layer.
        win._show_album_from_lyrics()
        _settled(win, app)
        _click_album(win)
        _wait(app, lambda: win._cover_motion.progress() >= 0.15, 2.0)
        assert win._cover_motion.active
        win.close()
        app.processEvents()
        assert not win._cover_motion.active and not win._cover_motion.isVisible()
        assert not win._cover_motion._timer.isActive()
    finally:
        try:
            win._shutdown_resources()
            win.close()
        finally:
            repo.close()
            app.processEvents()


def test_missing_cover_and_missing_lyrics_are_safe(tmp_path: Path) -> None:
    app = _app()
    win, repo, _library, _paths, _ids = _window(tmp_path, app, name="empty", with_cover=False, with_lyrics=False)
    try:
        assert win.album_tile.card.cover_artwork_rect() is None
        assert win.lyrics_view._cover is None and win.lyrics_narrow.view._cover is None
        for mode in ("standard", "immersive", "compact"):
            win._lyrics_mode = mode
            win._sync_lyrics_presentation()
            _pump(app, 40)
            _click_album(win)
            assert win._cover_motion.active and win._cover_motion.target_endpoint == 1
            if mode != "compact":
                assert win._cover_motion.plan is not None
                assert win._cover_motion.plan.cover is None
            _wait(app, lambda: win._cover_motion.progress() >= 0.35, 2.0)
            if mode == "compact":
                _return_click(win, mode)
            else:
                _escape(win, mode)
            _settled(win, app)
            assert not win._cover_motion.isVisible() and not win._lyrics_visible
            assert win.stage_stack.currentWidget() is win._stage_tiles
            assert win.album_stack.currentWidget() is win.album_tile
        # No-lyrics wilderness still runs its timers and stays frameless after motion.
        win._lyrics_mode = "compact"
        win._sync_lyrics_presentation()
        _pump(app, 30)
        _click_album(win)
        _settled(win, app)
        assert win.lyrics_narrow.view._lines == ()
        assert win.lyrics_narrow.view._timer.isActive()
        assert win.lyrics_narrow.view._cover is None
        _return_click(win, "compact")
        _settled(win, app)
        assert win.album_stack.currentWidget() is win.album_tile
    finally:
        _close(app, win, repo)


def test_timeline_seek_and_lyric_scroll_are_not_blocked_by_motion(tmp_path: Path) -> None:
    app = _app()
    win, repo, _library, _paths, _ids = _window(tmp_path, app, name="playback")
    try:
        win._lyrics_mode = "standard"
        win._sync_lyrics_presentation()
        _pump(app, 30)
        _click_album(win)
        _wait(app, lambda: win._cover_motion.active, 1.0)
        assert win._cover_motion.active
        # A real timeline seek acts immediately in the middle of the transition.
        t0 = time.perf_counter()
        win._on_timeline_seek(3300)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 150.0
        assert win._playhead_ms == 3300
        view = win.lyrics_view
        assert view._current_index == 1  # 00:02.00 line is current at 3.3 s
        assert win._cover_motion.active  # business response did not wait for / cancel motion
        _settled(win, app)
        assert view.isVisible() and not win._cover_motion.isVisible()
        assert view._current_index == 1
        # Ordinary lyric wheel preview and its 5 s return remain independent.
        pos_before = view._position_ms
        event = QWheelEvent(
            QPointF(30.0, 30.0), QPointF(30.0, 30.0), QPoint(0, 0), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
        )
        view.wheelEvent(event)
        assert view._browse_index == 2
        assert view._position_ms == pos_before  # preview never seeks
        # Finish the 480 ms row scroll, then force the 5 s preview timeout.
        view._visual_started -= 1.0
        view._on_animation_tick()
        view._browse_changed_at -= 5.1
        view._on_animation_tick()
        assert view._browse_index is None and view._animating
        view._visual_started -= 1.0
        view._on_animation_tick()
        assert view._visual_index == 1.0
    finally:
        _close(app, win, repo)


def test_classic_style_at_largest_font_uses_the_same_motion(tmp_path: Path) -> None:
    app = _app(style="classic", font_size=16)
    win, repo, _library, _paths, _ids = _window(tmp_path, app, name="classic16", style="classic", font_size=16)
    try:
        assert not ui.COLORS.get("mist")
        assert win._ui_font_size == 16
        for mode in ("standard", "immersive", "compact"):
            win._lyrics_mode = mode
            win._sync_lyrics_presentation()
            _pump(app, 40)
            _click_album(win)
            assert win._cover_motion.active
            if win._cover_motion.plan is not None and mode != "compact":
                assert win._cover_motion.plan.cover_from_radius in (0.0, 14.0)
                assert win._cover_motion.plan.cover_to_radius == 12.0
            _settled(win, app)
            assert not win._cover_motion.isVisible()
            if mode == "immersive":
                win._show_album_from_lyrics()
            elif mode == "standard":
                _return_click(win, mode)
            else:
                _escape(win, mode)
            _settled(win, app)
            assert win.stage_stack.currentWidget() is win._stage_tiles
            assert win.album_stack.currentWidget() is win.album_tile
            assert win.topbar.isVisible()
    finally:
        _close(app, win, repo)
