from PySide6.QtCore import QPoint, QPointF, Qt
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


def test_wheel_keeps_fractional_steps_after_subpixel_input():
    app = QApplication.instance() or QApplication([])
    bar = QScrollBar()
    bar.setRange(0, 100)
    scroll = SmoothScroll(bar)
    for _ in range(4):
        assert scroll.scroll(0.15)
    QTest.qWait(200)
    assert bar.value() == 1
