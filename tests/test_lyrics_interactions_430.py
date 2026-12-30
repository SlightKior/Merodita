from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.lyrics import ResolvedLyrics, parse_lyrics
from merodita.paths import AppPaths
from merodita.ui import main_window as ui
from merodita.ui.lyrics_view import (
    LYRIC_ANIMATION_SECONDS,
    LYRIC_BROWSE_RETURN_SECONDS,
    LyricsView,
)
from merodita.ui.theme import DEFAULT_FONT_FAMILY, apply_ui_theme
from merodita.ui.widgets import ReturnArrowButton


def _app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    apply_ui_theme(app, DEFAULT_FONT_FAMILY, 13, "mist_blue", "modern")
    return app


def _timed_view(mode: str = "compact") -> LyricsView:
    raw = "[00:01.00]第一句歌词\n[00:03.00]第二句歌词\n[00:05.00]第三句歌词"
    resolved = ResolvedLyrics(
        raw=raw,
        document=parse_lyrics(raw),
        source="embedded",
        source_label="内嵌歌词",
    )
    view = LyricsView(presentation=mode)
    view.set_content(
        resolved,
        track_id=1,
        title="测试歌曲",
        artist="歌手",
        duration_ms=60_000,
    )
    return view


def _wheel(view: LyricsView, delta_y: int) -> None:
    event = QWheelEvent(
        QPointF(30.0, 30.0),
        QPointF(30.0, 30.0),
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    view.wheelEvent(event)


def _wait(app: QApplication, condition, timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        app.processEvents()
        time.sleep(0.003)
        if time.monotonic() > end:
            raise TimeoutError("condition did not become true")
    app.processEvents()


def test_compact_is_frameless_while_standard_and_immersive_use_art_left_lyrics_right(
    tmp_path: Path,
) -> None:
    app = _app()
    cover_path = tmp_path / "cover.png"
    pixmap = QPixmap(80, 80)
    pixmap.fill(QColor("#D06A50"))
    assert pixmap.save(str(cover_path))
    compact = _timed_view("compact")
    compact.resize(220, 420)
    compact.set_content(
        ResolvedLyrics(
            raw="[00:01.00]第一句",
            document=parse_lyrics("[00:01.00]第一句"),
            source="embedded",
            source_label="内嵌歌词",
        ),
        track_id=1,
        cover_path=str(cover_path),
        duration_ms=60_000,
    )
    compact.show()
    app.processEvents()
    try:
        art, content = compact._content_geometry()
        assert art is None
        image = compact.grab().toImage()
        # No rounded card, fill or border is painted in compact mode.
        assert image.pixelColor(2, image.height() - 2).alpha() == 0
        assert image.pixelColor(image.width() - 2, image.height() - 2).alpha() == 0
    finally:
        compact.stop_animation()
        compact.deleteLater()
        app.processEvents()

    for mode, size in (("standard", (980, 620)), ("immersive", (1400, 820))):
        view = _timed_view(mode)
        view.resize(*size)
        view.set_content(
            ResolvedLyrics(
                raw="[00:01.00]第一句",
                document=parse_lyrics("[00:01.00]第一句"),
                source="embedded",
                source_label="内嵌歌词",
            ),
            track_id=1,
            cover_path=str(cover_path),
            duration_ms=60_000,
        )
        view.show()
        app.processEvents()
        try:
            art, content = view._content_geometry()
            assert art is not None and art.width() > 180
            assert content.left() > art.right()
            assert content.right() <= view.width()
            image = view.grab().toImage()
            # Full-bleed artwork background rather than a rounded card.
            assert image.pixelColor(1, 1).alpha() > 0
            assert image.pixelColor(art.center().toPoint()).alpha() > 0
        finally:
            view.stop_animation()
            view.deleteLater()
            app.processEvents()


def test_return_is_a_u_turn_arrow_button_and_clicking_lyrics_seeks_instead() -> None:
    app = _app()
    view = _timed_view("standard")
    view.resize(900, 560)
    view.set_position(3_300)
    view.show()
    app.processEvents()
    backs: list[bool] = []
    seeks: list[int] = []
    view.back_requested.connect(lambda: backs.append(True))
    view.seek_requested.connect(seeks.append)
    try:
        button = view.return_button
        assert isinstance(button, ReturnArrowButton)
        assert button.isVisible()
        assert button.accessibleName() == "返回主界面"
        arrow = button.grab().toImage()
        assert any(
            arrow.pixelColor(x, y).alpha() > 0
            for x in range(arrow.width())
            for y in range(arrow.height())
        )
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert backs == [True] and not seeks

        view.grab().toImage()  # paint populates visible lyric hit rectangles
        line = next(rect for index, rect in view._hit_lines if index == 2)
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=line.center().toPoint())
        app.processEvents()
        assert seeks[-1] == 5_000
        assert backs == [True]  # clicking lyrics does not return to the cover
    finally:
        view.stop_animation()
        view.deleteLater()
        app.processEvents()


def test_mouse_wheel_browses_lyrics_without_seeking_in_every_mode() -> None:
    app = _app()
    for mode in ("compact", "standard", "immersive"):
        view = _timed_view(mode)
        view.resize(360, 360) if mode == "compact" else view.resize(900, 560)
        view.set_position(20_000)
        view.show()
        app.processEvents()
        seeks: list[int] = []
        view.seek_requested.connect(seeks.append)
        try:
            _wheel(view, 120)
            assert seeks == []
            assert view._position_ms == 20_000
            assert view._current_index == 2  # playback line stays put
            assert view._browse_index == 1
            assert view._animating and view._visual_to == 1.0
            assert view._visual_index == 2.0  # no abrupt jump
            view._visual_started -= LYRIC_ANIMATION_SECONDS * 0.25
            view._on_animation_tick()
            assert 1.0 < view._visual_index < 2.0
            view._visual_started -= LYRIC_ANIMATION_SECONDS
            view._on_animation_tick()
            assert view._visual_index == 1.0 and not view._animating
            _wheel(view, -120)
            assert view._browse_index == 2
            _wheel(view, -120 * 10)
            assert view._browse_index == 2  # clamped at last lyric line
            assert seeks == []
            # Leaving it idle for a few seconds returns softly to playback.
            view._browse_changed_at -= LYRIC_BROWSE_RETURN_SECONDS + 0.1
            view._on_animation_tick()
            assert view._browse_index is None and view._animating
            assert view._visual_to == 2.0
            view._visual_started -= LYRIC_ANIMATION_SECONDS
            view._on_animation_tick()
            assert view._visual_index == 2.0
        finally:
            view.stop_animation()
            view.deleteLater()
            app.processEvents()


def test_wheel_and_click_lyrics_seek_the_real_player_position(tmp_path: Path) -> None:
    app = _app()
    paths = AppPaths(tmp_path / "profile")
    paths.ensure()
    repo = Repository(paths.db_path)
    audio = tmp_path / "long.wav"
    sf.write(audio, np.zeros((44100 * 20, 2), dtype=np.float32), 44100)
    track_id = repo.add_track(
        str(audio), "Long", "Artist", "", 20000, 44100, 2, "wav"
    ).id
    (tmp_path / "long.lrc").write_text(
        "[00:01.00]第一句\n[00:05.00]第二句\n[00:10.00]第三句", encoding="utf-8"
    )
    win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    _wait(app, lambda: win._current_track is not None and not win._render_pending)
    try:
        win._load_track(track_id, autoplay=False)
        _wait(app, lambda: not win._render_pending)
        win._toggle_lyrics_view()
        win.player.seek_ms(3_300)
        win._playhead_ms = 3_300
        win.lyrics_narrow.view.set_position(3_300)
        app.processEvents()
        view = win.lyrics_narrow.view
        view._visual_index = float(view._current_index)
        view._animating = False
        view.grab().toImage()
        line = next(rect for index, rect in view._hit_lines if index == 1)
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=line.center().toPoint())
        app.processEvents()
        assert win._playhead_ms == 5_000
        assert abs(win.player.position_ms - 5_000) <= 20
        assert view._current_index == 1
        assert view._animating and view._visual_to == 1.0
        assert view._visual_index != 1.0  # seek scrolls softly instead of snapping
        _wheel(view, -120)
        app.processEvents()
        # Scrolling only previews the next lyric; playback is untouched.
        assert view._browse_index == 2
        assert view._position_ms == 5_000
        assert win._playhead_ms == 5_000
        assert abs(win.player.position_ms - 5_000) <= 20
        assert view._current_index == 1
        assert view._animating and view._visual_to == 2.0
        view._visual_started -= LYRIC_ANIMATION_SECONDS
        view._on_animation_tick()
        view.grab().toImage()
        line = next(rect for index, rect in view._hit_lines if index == 2)
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=line.center().toPoint())
        app.processEvents()
        assert win._playhead_ms == 10_000
        assert abs(win.player.position_ms - 10_000) <= 20
        assert view._current_index == 2
    finally:
        win._shutdown_resources()
        win.close()
        repo.close()
        app.processEvents()

def test_browse_marker_timestamp_and_seek_button_in_every_layout() -> None:
    app = _app()
    for mode in ("compact", "standard", "listening", "immersive"):
        view = _timed_view(mode)
        view.resize(220, 420) if mode == "compact" else view.resize(1150, 650)
        raw = "[offset:+250]\n[00:01.00]当前句\n[00:05.00]选中句\n[00:10.00]下一句"
        view.set_content(
            ResolvedLyrics(raw=raw, document=parse_lyrics(raw), offset_ms=500),
            track_id=2, duration_ms=60_000,
        )
        view.set_position(2_000)
        view.show()
        app.processEvents()
        seeks = []
        view.seek_requested.connect(seeks.append)
        try:
            point = view._content_geometry()[1].center()
            event = QWheelEvent(
                point, QPointF(view.mapToGlobal(point.toPoint())), QPoint(), QPoint(0, -120),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
            )
            QApplication.sendEvent(view, event)
            assert view.browse_button.isVisible()
            assert view.browse_button.text() == "▶  00:05"
            assert view._content_geometry()[1].contains(view.browse_button.geometry().center())
            assert seeks == []
            QTest.mouseClick(view.browse_button, Qt.LeftButton)
            assert seeks == [5_750]
            assert view._browse_index is None and not view.browse_button.isVisible()
        finally:
            view.stop_animation()
            view.close()
            view.deleteLater()
            app.processEvents()


def test_rapid_lyric_scroll_keeps_display_continuous() -> None:
    app = _app()
    raw = "\n".join(f"[00:{i:02}.00]Line {i}" for i in range(20))
    view = LyricsView(presentation="listening")
    view.resize(1050, 640)
    view.set_content(ResolvedLyrics(raw=raw, document=parse_lyrics(raw)), track_id=1, duration_ms=20_000)
    view.show()
    app.processEvents()
    changes = []
    view.scrolling_changed.connect(changes.append)
    try:
        view.set_position(5_000)
        view.stop_animation()
        changes.clear()
        before = view._visual_index
        assert view._browse_step(8)
        assert view._browse_index == 13
        assert view._visual_index == before
        assert view.scrolling and changes == [True]
        view._visual_started -= view._duration / 2
        view._on_animation_tick()
        middle = view._visual_index
        assert before < middle < 13
        assert view._browse_step(-10)
        assert view._browse_index == 3
        assert abs(view._visual_index - middle) < 0.1
        view._visual_started -= view._duration
        view._on_animation_tick()
        assert view._visual_index == 3
        assert not view.scrolling and changes == [True, False]
    finally:
        view.close()
