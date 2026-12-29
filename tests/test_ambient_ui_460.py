from __future__ import annotations

import json
import time
import gc
from pathlib import Path

import pytest
import numpy as np
import soundfile as sf
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.paths import AppPaths
from merodita.ui import main_window as ui
from merodita.ui.ambient_page import AmbientLayerCard, AmbientPage
from merodita.ui.theme import apply_ui_theme


def _window(tmp_path, *, theme="mist_blue", style="modern", font_size=13, size=(1440, 900)):
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    apply_ui_theme(app, "Microsoft YaHei UI", font_size, theme, style)
    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
    calls = []

    def fake_set_ambient(mix, **kwargs):
        calls.append((None if mix is None else mix.clone(), dict(kwargs)))

    win.player.set_ambient = fake_set_ambient
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.resize(*size)
    win.show()
    app.processEvents()
    win.top_plugins_button.click()
    win.plugin_workspace.select_plugin(3)
    app.processEvents()
    return app, paths, repo, win, calls


def _close(app, win, repo):
    win._shutdown_resources()
    win.close()
    win.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    repo.close()
    gc.collect()
    app.processEvents()


def test_environment_placeholder_is_replaced_and_status_survives_navigation(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        workspace = win.plugin_workspace
        page = workspace.environment_page
        assert isinstance(page, AmbientPage)
        assert workspace.pages[3] is page and workspace.selected_plugin == "ambient"
        assert [card.title_label.text() for card in workspace._cards] == [
            "Crossfeed", "场景混响", "器材模拟", "环境声"
        ]
        assert workspace._cards[3].status_label.text() == "关闭 · 雨落窗前 · 总量 18%"
        assert page.card_status() == ("关闭 · 雨落窗前 · 总量 18%", False)
        assert page.enable_button.isChecked() is False
        assert page.preview_button.text() == "▶ 试听"
        assert page.saved_combo.count() == 1
        assert len(page._tiles) == 9 and len(page.preset_buttons) == 4
        # Switching the module rail stops a preview without touching other modules.
        page.start_preview()
        assert page._preview_active and calls[-1][0].name == "雨落窗前"
        workspace.select_plugin(1)
        app.processEvents()
        assert not page._preview_active
        assert calls[-1][0] is None
        workspace.select_plugin(3)
        assert workspace.selected_plugin == "ambient" and page.status_label.text()
    finally:
        _close(app, win, repo)


def test_preview_is_draft_only_apply_continuity_and_restore(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        page._load_builtin_mix("amb_103")  # 檐下听雷, includes a random thunder layer
        card = page._layer_cards[page._draft.layers[0].uid]
        card.level_spin.setValue(71)
        page.master_slider.setValue(44)
        assert page._dirty() and page.state_badge.text() == "未应用"
        assert page.apply_button.isEnabled()
        assert page.store.enabled is False
        assert page.store.effective.master == 18
        assert not paths.ambient_config_path.exists()
        assert not calls  # editing alone never touches the output stream
        page.preview_button.click()
        app.processEvents()
        mix, options = calls[-1]
        assert page._preview_active and page.state_badge.text() == "试听中"
        assert page.preview_button.text() == "■ 停止试听"
        assert mix.name == "檐下听雷" and mix.master == 44 and mix.layers[0].level == 71
        assert options["follow"] is False and options["open_output"] is True
        # Every edit is live while previewing, but still absent from persisted state.
        page.master_spin.setValue(53)
        assert calls[-1][0].master == 53 and len(calls) == 2
        assert page.store.effective.master == 18
        page.preview_button.click()
        assert not page._preview_active and calls[-1][0] is None
        assert page.master_slider.value() == 53 and page._dirty()
        # Restore discards the draft and returns to applied values, not to the builtin.
        page.restore_button.click()
        assert page._draft.master == 18 and not page._dirty()
        assert page._origin == "builtin" and page._base_id == "amb_101"
        # Unsaved edits survive leaving/re-entering the module.
        page._load_builtin_mix("amb_204")
        page.master_spin.setValue(61)
        page.on_leave()
        page.on_enter()
        assert page._draft.master == 61 and page._dirty()
        # Preview → Apply keeps the bus running and persists exactly once.
        page.enable_button.setChecked(True)
        page.follow_combo.setCurrentIndex(page.follow_combo.findData(False))
        page.preview_button.click()
        assert page._preview_active and calls[-1][0].name == "远海入眠"
        count = len(calls)
        page.apply_button.click()
        app.processEvents()
        assert page._dirty() is False and not page._preview_active
        assert page.apply_button.isEnabled() is False
        assert page.store.enabled and not page.store.follow_music
        assert page.store.effective.master == 61
        assert len(calls) >= count
        assert calls[-1][0].name == "远海入眠" and calls[-1][0].master == 61
        assert calls[-1][1]["follow"] is False and calls[-1][1]["open_output"] is True
        raw = json.loads(paths.ambient_config_path.read_text(encoding="utf-8"))
        assert raw["enabled"] is True and raw["follow_music"] is False and raw["effective"]["master"] == 61
        assert page._session_running and page.card_status()[1] is True
        # Leaving does not stop an independent applied session.
        page.on_leave()
        assert page._preview_active is False and calls[-1][0] is not None
        assert win.plugin_workspace._cards[3].status_label.text().startswith("独立播放")
        page.on_enter()
        # Reapply with follow mode resumes the same bus; no duplicate stream.
        page.follow_combo.setCurrentIndex(page.follow_combo.findData(True))
        page.apply_button.click()
        assert calls[-1][0] is not None and calls[-1][1]["follow"] is True
        assert calls[-1][1]["open_output"] is False
    finally:
        _close(app, win, repo)


def test_preset_switch_undo_keeps_focus_and_preserves_modifications(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        page._load_builtin_mix("amb_201")
        page._layer_cards[page._draft.layers[0].uid].pan_spin.setValue(-37)
        original_uid = page._draft.layers[0].uid
        page._load_builtin_mix("amb_102")
        assert page._draft.name == "午夜高架"
        assert page.undo_bar.isVisible() and page._discarded_undo is not None
        page.undo_button.click()
        app.processEvents()
        assert page._draft.name == "潮汐来信"
        assert page._draft.layers[0].uid == original_uid
        assert page._draft.layers[0].pan == -37
        assert not page.undo_bar.isVisible() and page._dirty()
        # Clicking a category changes the shown four recipes; choosing a chip
        # updates the draft without rebuilding the image grid or dropping focus.
        tile = page._tiles[4]
        tile.setFocus()
        page._tile_clicked(tile.item_id)
        app.processEvents()
        assert page._draft.art == 4 and page._draft.name == "街角咖啡馆"
        assert len(page._tiles) == 9 and len(page.preset_buttons) == 4
        assert page.preset_buttons[0].text() == "街角咖啡馆"
        chosen_chip = page.preset_buttons[2]
        chosen_chip.setFocus()
        chosen_chip.click()
        app.processEvents()
        assert page._draft.name == "深夜工位" and chosen_chip.isChecked()
        # The same live button survives the recipe switch (not deleted/rebuilt),
        # which is what lets Qt keep keyboard focus on it in a visible window.
        from shiboken6 import isValid
        assert isValid(chosen_chip) and page.preset_buttons[2] is chosen_chip
        assert page._chips_category == 4
        # Leaving preview also clears the modal state and shows the original applied value.
        page.start_preview()
        page._escape_pressed()
        assert not page._preview_active and calls[-1][0] is None
        page._escape_pressed()
        app.processEvents()
        assert win._current_page == "player"
    finally:
        _close(app, win, repo)


def test_layer_controls_sync_add_remove_mute_solo_and_max_six(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        assert len(page._draft.layers) == 3
        card = next(iter(page._layer_cards.values()))
        card.level_spin.setValue(77)
        assert card.level_slider.value() == 77 and card.layer.level == 77
        card.pan_spin.setValue(-42)
        assert card.pan_slider.value() == -42 and card.layer.pan == -42
        card.mute_button.click()
        assert card.layer.muted and card.mute_button.isChecked()
        card.solo_button.click()
        assert card.layer.solo and card.solo_button.isChecked()
        card.remove_button.click()
        app.processEvents()
        assert len(page._draft.layers) == 2 and len(page._layer_cards) == 2
        # Add until full; duplicates of present sources are omitted, cap enforced.
        while len(page._draft.layers) < 6:
            index = next(i for i in range(1, page.add_combo.count()) if page.add_combo.itemData(i))
            page._add_source_activated(index)
            app.processEvents()
        assert len(page._draft.layers) == 6 and len(page._layer_cards) == 6
        assert not page.add_combo.isEnabled() and page.add_combo.currentText() == "已满 6 层"
        # Builtin event intervals are editable, clamped and persisted as integers.
        event_card = next(
            card for card in page._layer_cards.values()
            if card.source.is_event
        )
        event_card.low_spin.setValue(70)
        event_card.high_spin.setValue(50)
        assert event_card.layer.interval_min_s == event_card.layer.interval_max_s == 50.0
        assert page.master_slider.value() == page.master_spin.value() == 18
    finally:
        _close(app, win, repo)


def test_sleep_timer_last_ten_seconds_fades_and_never_touches_music_state(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        page._load_builtin_mix("amb_401")
        page.enable_button.setChecked(True)
        page.follow_combo.setCurrentIndex(page.follow_combo.findData(False))
        page.timer_combo.setCurrentIndex(page.timer_combo.findData(-1))
        page.custom_minutes.setValue(45)
        assert page.custom_minutes.isVisible() and page.apply_button.isEnabled()
        assert page.apply_draft()
        assert page._session_running
        assert page._draft_timer_minutes == 45
        # First tick with independent output running starts a monotonic deadline.
        page._tick()
        assert page._timer_deadline is not None
        remaining = page._timer_deadline - time.monotonic()
        assert 44 * 60 < remaining <= 45 * 60
        page._timer_deadline = time.monotonic() + 4.0
        page._tick()
        app.processEvents()
        assert 0.30 < page._last_timer_gain < 0.50
        assert page.countdown_label.text().endswith("后停止")
        assert win.player.playing is False and win._current_track is None
        # Timer expiry emits an explicit off request, keeps persisted enabled flag,
        # and leaves the transport for music untouched.
        page._timer_deadline = time.monotonic() - 0.01
        page._tick()
        app.processEvents()
        assert calls[-1][0] is None and page._last_timer_gain == 0.0
        assert page._session_running is False and page._draft_enabled is True
        assert page.store.enabled is True
        assert page.transport_button.text().startswith("▶ 开始独立播放")
        assert page.transport_button.isEnabled()
        # Restart is explicit and resets the fade for a fresh session.
        page.transport_button.click()
        assert page._session_running and calls[-1][0] is not None
        assert page._last_timer_gain == 1.0
        # Preset timer choice works without custom spin, and editing a draft timer
        # never resets a running applied countdown.
        old_deadline = page._timer_deadline
        page._timer_deadline = time.monotonic() + 100.0
        page.timer_combo.setCurrentIndex(page.timer_combo.findData(15))
        assert page._draft_timer_minutes == 15 and page.store.timer_minutes == 45
        assert page._timer_deadline == pytest.approx(time.monotonic() + 100.0, abs=0.05)
        assert page._dirty()
    finally:
        _close(app, win, repo)


def test_restart_restores_config_but_independent_requires_explicit_start(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        page._load_builtin_mix("amb_601")
        page.master_spin.setValue(38)
        page.enable_button.setChecked(True)
        page.follow_combo.setCurrentIndex(page.follow_combo.findData(False))
        assert page.apply_draft()
    finally:
        _close(app, win, repo)
    # Fresh process-equivalent objects on the same isolated profile.
    app2, _, repo2, win2, calls2 = _window(tmp_path)
    try:
        restored = win2.plugin_workspace.environment_page
        assert restored._applied.name == "夜行列车" and restored._applied.master == 38
        assert restored._draft.name == "夜行列车" and restored._draft.master == 38
        assert restored._draft_enabled and not restored._draft_follow
        assert restored._session_running is False
        assert restored.playback_request()[0] is None and not calls2
        assert restored.transport_button.text() == "▶ 开始独立播放"
        assert restored.card_status()[0].startswith("独立播放 · 待开始")
        restored.transport_button.click()
        app2.processEvents()
        assert restored._session_running and calls2[-1][0].name == "夜行列车"
        assert calls2[-1][1]["follow"] is False and calls2[-1][1]["open_output"] is True
    finally:
        _close(app2, win2, repo2)


def test_saving_duplicating_deleting_and_filtering_my_mixes(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        page._load_builtin_mix("amb_402")
        page.master_spin.setValue(47)
        saved = page.save_mix("暖炉小读")
        assert saved is not None and page._origin == "user" and page._base_id == saved.id
        assert page._dirty()  # saved, but not yet applied
        assert page.saved_combo.currentText() == "暖炉小读"
        page.favorite_button.click()
        assert saved.id in page.store.favorites and page.favorite_button.isChecked()
        page._duplicate_current()
        assert len(page.store.user_mixes) == 2
        assert page._draft.name == "暖炉小读 副本"
        page._set_filter(2)
        app.processEvents()
        assert len(page._tiles) == 2 and {tile.name for tile in page._tiles} == {"暖炉小读", "暖炉小读 副本"}
        page._set_filter(1)
        app.processEvents()
        assert [tile.name for tile in page._tiles] == ["暖炉小读"]
        page.search_edit.setText("副本")
        app.processEvents()
        assert page._tiles == [] or page.empty_label.isVisible()
        page.search_edit.setText("")
        page._set_filter(0)
        app.processEvents()
        assert len(page._tiles) == 9 and page._tiles[0].subtitle == ""
        # New draft starts empty with no persisted user mix until explicitly saved.
        before = len(page.store.user_mixes)
        page._new_draft()
        assert not page._draft.layers and page._origin == "new"
        assert not page.save_button.isEnabled() and not page.preview_button.isEnabled()
        page._add_source_activated(1)
        assert len(page._draft.layers) == 1 and page.save_button.isEnabled()
        page._layer_cards[page._draft.layers[0].uid].remove_button.click()
        assert len(page._draft.layers) == 0
        assert len(page.store.user_mixes) == before
    finally:
        _close(app, win, repo)


def test_theme_layout_matrix_keeps_ambient_controls_alive(tmp_path):
    from merodita.ui.theme import THEME_OPTIONS, STYLE_OPTIONS, build_style_sheet

    app, paths, repo, win, calls = _window(tmp_path, size=(1320, 800), font_size=16)
    try:
        page = win.plugin_workspace.environment_page
        # The shared theme builder is pure and fast to validate for all 26
        # combinations (13 palettes × modern/classic).
        for theme_key, _theme_label in THEME_OPTIONS:
            for style_key, _style_label in STYLE_OPTIONS:
                sheet = build_style_sheet("Microsoft YaHei UI", 16, theme_key, style_key)
                assert "PluginPanel" in sheet and page.styleSheet()
        # Live re-theme the whole Qt window in light and dark palettes and
        # both layout families. A separate capture run exercises every theme.
        for theme_key, style_key in (
            ("mist_blue", "modern"), ("mist_navy", "modern"),
            ("blue", "classic"), ("red", "classic"),
        ):
                apply_ui_theme(app, "Microsoft YaHei UI", 16, theme_key, style_key)
                win._sync_interface_style()
                app.processEvents()
                pixmap = win.grab()
                assert not pixmap.isNull() and pixmap.width() >= 1320
                assert page.preview_button.isVisible() and page.apply_button.isVisible()
                assert page.import_button.isVisible() and page.add_combo.isVisible()
                assert page.layer_scroll.isVisible() and page.master_slider.isVisible()
                assert page.styleSheet() and "AmbientPageTitle" in page.styleSheet()
        # With maximum UI font and minimum window size, footer actions stay
        # inside the page bounds so they remain reachable even when layers scroll.
        bottom = page.mapTo(win, page.rect().bottomLeft()).y()
        for button in (page.preview_button, page.restore_button, page.apply_button, page.save_button):
            lower = button.mapTo(win, button.rect().bottomLeft()).y()
            assert lower <= bottom + 1
            assert button.width() > 20 and button.height() > 20
    finally:
        _close(app, win, repo)


def test_import_recording_button_adds_persistent_custom_source_to_draft(tmp_path):
    app, paths, repo, win, calls = _window(tmp_path)
    try:
        page = win.plugin_workspace.environment_page
        assert page.import_button.isVisible() and "导入录音" in page.import_button.toolTip()
        source_wave = tmp_path / "我录的窗外雨.wav"
        t = np.arange(48000, dtype=np.float32) / 48000
        sf.write(source_wave, 0.15 * np.sin(2 * np.pi * 330 * t), 48000, subtype="PCM_16")
        layer = page.add_recording(source_wave)
        app.processEvents()
        assert layer is not None and len(page._draft.layers) == 4
        imported = page.store.sources[layer.source]
        assert not imported.builtin and imported.name == "我录的窗外雨"
        assert page.store.recording_file(layer.source).parent.name == "imports"
        card = page._layer_cards[layer.uid]
        assert card.mode_combo is not None and card.mode_combo.currentData() == "loop"
        assert card.title_label.text() == "我录的窗外雨"
        assert not card.missing_widget.isVisible()
        assert page._dirty() and page.apply_button.isEnabled()
        # Imported layers can switch to random event playback with bounds.
        card.mode_combo.setCurrentIndex(card.mode_combo.findData("random"))
        card.low_spin.setValue(25)
        card.high_spin.setValue(60)
        assert layer.mode == "random" and layer.interval_min_s == 25.0 and layer.interval_max_s == 60.0
        assert page._preview_active is False
        # Applying persists the imported source by relative ID and manual mode.
        page.enable_button.setChecked(True)
        assert page.apply_draft()
        raw = json.loads(paths.ambient_config_path.read_text(encoding="utf-8"))
        saved_layer = raw["effective"]["layers"][-1]
        assert saved_layer["source"] == layer.source and saved_layer["mode"] == "random"
        assert raw["effective"]["layers"][-1]["interval_max_s"] == 60.0
        # Duplicate content returns the same source rather than copying bytes again.
        first_count = len(list((paths.root / "ambient" / "imports").glob("*.wav")))
        same = page.add_recording(source_wave, "同一段")
        assert same is not None and same.source == layer.source
        assert len(list((paths.root / "ambient" / "imports").glob("*.wav"))) == first_count
    finally:
        _close(app, win, repo)


class _NullOutputStream:
    def __init__(self, **kwargs):
        self.active = False
        self.kwargs = kwargs
        self.stops = 0
        self.closes = 0

    def start(self):
        self.active = True

    def stop(self):
        self.active = False
        self.stops += 1

    def close(self):
        self.active = False
        self.closes += 1


def test_real_page_preview_uses_shared_output_stream_even_without_a_song(tmp_path, monkeypatch):
    import numpy as np

    app, paths, repo, win, calls = _window(tmp_path)
    try:
        # Restore the real PlaybackEngine method instead of the recording fake.
        del win.player.set_ambient
        win.player.set_volume(0.8)
        monkeypatch.setattr("merodita.player.sd.OutputStream", _NullOutputStream)
        page = win.plugin_workspace.environment_page
        page._load_builtin_mix("amb_101")
        assert page.start_preview()
        app.processEvents()
        stream = win.player._stream
        assert isinstance(stream, _NullOutputStream) and stream.active
        selected_rate = win._render_sample_rate()
        assert selected_rate in (44100, 48000, 96000)
        assert stream.kwargs["samplerate"] == selected_rate and stream.kwargs["channels"] == 2
        assert page.audio.wait_ready(8.0)
        assert page.audio.sample_rate == selected_rate
        output = []
        for _ in range(65):
            block = np.zeros((1024, 2), dtype=np.float32)
            win.player._callback(block, 1024, None, None)
            output.append(block)
        final = output[-1]
        assert float(np.max(np.abs(final))) > 0.0005
        assert win.player.position_frames == 0 and not win.player.playing and not win.player.finished
        assert page.audio.snapshot()["missing"] == []
        # Returning to the player page stops preview and fades the shared bus.
        win._show_page("player")
        app.processEvents()
        assert not page._preview_active
        for _ in range(25):
            block = np.zeros((1024, 2), dtype=np.float32)
            win.player._callback(block, 1024, None, None)
        assert float(np.max(np.abs(block))) == 0.0
        assert win.player._stream is stream  # fade completed without reopening
    finally:
        _close(app, win, repo)
