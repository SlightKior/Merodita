from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from merodita.models import SegmentDraft
from merodita.ui.listening import ListeningProgress
from merodita.ui.widgets import WaveformTimeline


def test_listening_scrub_previews_and_commits_the_release_position():
    app = QApplication.instance() or QApplication([])
    progress = ListeningProgress()
    progress.resize(612, 46)
    progress.sync(12000, 60000, None)
    seeks = []
    progress.seek.connect(seeks.append)

    QTest.mousePress(progress, Qt.LeftButton, pos=QPoint(306, 38))
    QTest.mouseMove(progress, QPoint(546, 38))
    assert progress.value() == 54000
    QTest.mouseMove(progress, QPoint(186, 38))
    progress.sync(15000, 60000, None)
    assert progress.value() == 18000
    assert seeks == []

    QTest.mouseRelease(progress, Qt.LeftButton, pos=QPoint(246, 38))
    assert progress.value() == 24000
    assert seeks == [24000]
    QTest.mouseClick(progress, Qt.LeftButton, pos=QPoint(306, 38))
    QTest.keyClick(progress, Qt.Key_Right)
    assert seeks == [24000, 30000, 35000]
    app.processEvents()


def test_professional_scrub_preserves_playback_clock_and_segment_selection():
    app = QApplication.instance() or QApplication([])
    timeline = WaveformTimeline()
    timeline.resize(628, 122)
    timeline.set_waveform(60000, None)
    timeline.set_segments([SegmentDraft(0, 30000, 1), SegmentDraft(30000, 60000, 2)], {})
    timeline.set_playhead(10000)
    seeks, segments = [], []
    timeline.seek_requested.connect(seeks.append)
    timeline.seek_requested.connect(timeline.set_playhead)
    timeline.segment_clicked.connect(segments.append)

    QTest.mousePress(timeline, Qt.LeftButton, pos=QPoint(134, 40))
    QTest.mouseMove(timeline, QPoint(554, 40))
    QTest.mouseMove(timeline, QPoint(434, 40))
    timeline.set_playhead(15000)
    assert timeline.playhead_ms == 15000
    assert timeline._display_position() == 42000
    assert seeks == []

    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(374, 40))
    assert timeline._display_position() == 36000
    assert seeks == [36000]
    assert segments == [0]
    QTest.mouseClick(timeline, Qt.LeftButton, pos=QPoint(614, 40))
    assert seeks == [36000, 60000]
    assert segments == [0, 1]

    timeline.show()
    QTest.mousePress(timeline, Qt.LeftButton, pos=QPoint(74, 40))
    timeline.hide()
    QTest.mouseRelease(timeline, Qt.LeftButton, pos=QPoint(614, 40))
    assert not timeline.scrubbing
    assert seeks == [36000, 60000]
    app.processEvents()
