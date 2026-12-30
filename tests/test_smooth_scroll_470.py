from PySide6.QtCore import QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QScrollBar

from merodita.ui.input_guard import install_wheel_guard
from merodita.ui.smooth_scroll import SmoothScroll


def _send_wheel(widget, angle=0, pixels=0):
    point = QPoint(30, 30)
    event = QWheelEvent(
        QPointF(point), QPointF(widget.mapToGlobal(point)), QPoint(0, pixels), QPoint(0, angle),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollPhase.ScrollUpdate if pixels else Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


def test_continuous_wheel_accumulates_and_reverses_from_visible_position():
    app = QApplication.instance() or QApplication([])
    guard = install_wheel_guard(app)
    listing = QListWidget()
    listing.addItems([str(i) for i in range(300)])
    listing.resize(380, 300)
    listing.show()
    app.processEvents()
    bar = listing.verticalScrollBar()
    viewport = listing.viewport()
    try:
        guard.set_motion_enabled(True)
        _send_wheel(viewport, -120)
        QTest.qWait(200)
        step = bar.value()
        assert step > 0
        bar.setValue(0)
        _send_wheel(viewport, -120)
        _send_wheel(viewport, -120)
        QTest.qWait(200)
        assert bar.value() == step * 2

        _send_wheel(viewport, -120)
        QTest.qWait(55)
        before_reverse = bar.value()
        _send_wheel(viewport, 120)
        QTest.qWait(200)
        assert bar.value() == before_reverse - step

        before_pixels = bar.value()
        _send_wheel(viewport, pixels=-12)
        assert bar.value() == before_pixels + 12

        guard.set_motion_enabled(False)
        before_native = bar.value()
        _send_wheel(viewport, -120)
        assert bar.value() > before_native
    finally:
        guard.set_motion_enabled(True)
        listing.close()


def test_custom_wheel_distance_preserves_trackpad_pixels_and_disabled_motion():
    app = QApplication.instance() or QApplication([])
    guard = install_wheel_guard(app)
    listing = QListWidget()
    listing.wheel_notch_pixels = 72
    listing.addItems([str(i) for i in range(300)])
    listing.resize(380, 300)
    listing.show()
    app.processEvents()
    bar = listing.verticalScrollBar()
    try:
        guard.set_motion_enabled(True)
        _send_wheel(listing.viewport(), -120)
        QTest.qWait(220)
        assert bar.value() == 72
        _send_wheel(listing.viewport(), pixels=-14)
        assert bar.value() == 86
        guard.set_motion_enabled(False)
        _send_wheel(listing.viewport(), -120)
        assert bar.value() == 158
    finally:
        guard.set_motion_enabled(True)
        listing.close()


def test_wheel_keeps_fractional_steps_after_subpixel_input():
    app = QApplication.instance() or QApplication([])
    bar = QScrollBar()
    bar.setRange(0, 100)
    scroll = SmoothScroll(bar)
    for _ in range(4):
        assert scroll.scroll(0.15)
    QTest.qWait(200)
    assert bar.value() == 1


def test_wheel_produces_frames_during_a_rapid_input_burst():
    app = QApplication.instance() or QApplication([])
    bar = QScrollBar()
    bar.setRange(0, 10000)
    bar.setPageStep(500)
    scroll = SmoothScroll(bar)
    frames = []
    bar.valueChanged.connect(frames.append)
    events = []
    input_timer = QTimer()
    input_timer.setTimerType(Qt.TimerType.PreciseTimer)

    def wheel():
        events.append(bar.value())
        scroll.scroll(18)

    input_timer.timeout.connect(wheel)
    input_timer.start(5)
    QTest.qWait(180)
    input_timer.stop()
    assert len(events) >= 5
    assert len(frames) >= 3 and frames == sorted(frames)
    QTest.qWait(200)
    assert bar.value() == len(events) * 18

def test_waveform_reuses_raster_during_sidebar_reflow(tmp_path):
    import numpy as np

    from merodita.audio_io import WaveformData
    from merodita.ui.widgets import WaveformTimeline

    app = QApplication.instance() or QApplication([])
    timeline = WaveformTimeline()
    amplitudes = np.linspace(0.1, 0.9, 120, dtype=np.float32)
    timeline.set_waveform(1000, WaveformData(-amplitudes, amplitudes, len(amplitudes)))
    timeline.resize(600, 122)
    area = timeline._usable_rect()
    initial = timeline._mist_bars(area)
    timeline.set_interactive_resize(True)
    timeline.resize(450, 122)
    assert timeline._mist_bars(timeline._usable_rect()) is initial
    timeline.set_interactive_resize(False)
    final = timeline._mist_bars(timeline._usable_rect())
    assert final is not initial
    assert final[0].deviceIndependentSize().width() < initial[0].deviceIndependentSize().width()
    timeline.close()
    app.processEvents()
