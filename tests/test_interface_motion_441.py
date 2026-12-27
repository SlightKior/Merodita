"""Integration coverage for the 4.4.1 interface motion controls."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from merodita.ui.cover_motion import MOTION_STYLES, full_duration_ms, motion_channels
from merodita.ui.motion_preferences import MotionPreferences
from merodita.ui.motion_settings import MotionSettingsPage
from test_cover_motion_441 import _app, _click_album, _close, _settled, _window


@pytest.mark.parametrize("mode", ["compact", "standard", "immersive"])
def test_motion_variants_are_distinct_and_keep_endpoints(mode):
    midpoint = set()
    for key in MOTION_STYLES:
        start = motion_channels(mode, 0, key)
        finish = motion_channels(mode, 1, key)
        assert (start.cover, start.album_alpha, start.foreground_alpha) == (0, 1, 0)
        assert (finish.cover, finish.album_alpha, finish.foreground_alpha) == (1, 0, 1)
        assert full_duration_ms(mode, 1, key) > 0
        midpoint.add(motion_channels(mode, 0.5, key))
    assert len(midpoint) == len(MOTION_STYLES)


def test_preferences_survive_reopen_and_preview_is_disposable(tmp_path):
    app = _app()
    path = str(tmp_path / "prefs.ini")
    settings = QSettings(path, QSettings.Format.IniFormat)
    settings.setValue("motion/style", "invalid")
    assert MotionPreferences.load(settings) == MotionPreferences()
    preferences = MotionPreferences(False, "page", False, True, False)
    preferences.save(settings)
    settings.sync()
    reopened = QSettings(path, QSettings.Format.IniFormat)
    assert MotionPreferences.load(reopened) == preferences

    host = QWidget()
    page = MotionSettingsPage(preferences, None)
    page.setParent(host)
    host.resize(640, 480)
    page.resize(host.size())
    host.show()
    app.processEvents()
    page.preview.play("page")
    assert page.preview.overlay.active
    page.preview.play("page")
    assert page.preview.overlay.target_endpoint == 0
    host.hide()
    assert page.preview.overlay.plan is None
    assert MotionPreferences.load(reopened) == preferences


def test_track_fade_releases_its_cached_frame():
    from merodita.ui.micro_motion import PaintFade

    _app()
    widget = QWidget()
    widget.resize(80, 40)
    fade = PaintFade(widget, 320)
    fade.capture(lambda painter: None)
    fade.begin()
    assert fade.duration() == 320
    fade.setCurrentTime(160)
    assert 0.0 < fade.currentValue() < 1.0
    fade.setCurrentTime(320)
    assert fade.previous is None


def test_player_motion_settings_and_track_change_boundaries(tmp_path):
    app = _app()
    window, repo, _, paths, ids = _window(tmp_path, app, two_tracks=True)
    try:
        window._lyrics_mode = "standard"
        window._sync_lyrics_presentation()
        window._motion_preferences = MotionPreferences(style="focus")
        _click_album(window)
        assert window._cover_motion.plan.style == "focus"
        _settled(window, app)
        window._load_track(ids[1], autoplay=False)
        assert window._current_track.id == ids[1]
        assert window.lyrics_view.background_fade.previous is not None
        assert window.lyrics_view.artwork_fade.previous is not None
        window._load_track(ids[0], autoplay=False)
        assert window._current_track.id == ids[0]
        assert window.lyrics_view.background_fade.previous is not None
        window._set_track_favorite(ids[0], True)
        assert repo.get_track(ids[0]).favorite
        assert window.favorite_button._feedback.state() == window.favorite_button._feedback.State.Running

        button = window.immersive_page.play_button
        button.setEnabled(True)
        QTest.mousePress(button, Qt.MouseButton.LeftButton)
        assert button._feedback.state() == button._feedback.State.Running
        button.setDown(False)

        window._open_settings()
        dialog = window._embedded_pages["settings"]
        initial = window._motion_preferences
        dialog.motion_page.enabled.setChecked(False)
        dialog.reject()
        assert window._motion_preferences == initial
        window._open_settings()
        dialog = window._embedded_pages["settings"]
        dialog.motion_page.enabled.setChecked(False)
        dialog.motion_page.style.setCurrentIndex(dialog.motion_page.style.findData("page"))
        dialog.accept()
        expected = replace(initial, enabled=False, style="page")
        assert window._motion_preferences == expected
        assert MotionPreferences.load(QSettings(str(paths.settings_path), QSettings.Format.IniFormat)) == expected
        assert window.lyrics_view.background_fade.previous is None
        window._show_album_from_lyrics()
        _click_album(window)
        assert window._lyrics_visible
        assert not window._cover_motion.active
    finally:
        _close(app, window, repo)
