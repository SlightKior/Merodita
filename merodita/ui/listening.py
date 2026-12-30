"""Compact listening controls shared by the immersive view."""
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QEasingCurve, QEvent, QLineF, QPoint, QPropertyAnimation, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFrame, QHeaderView, QHBoxLayout, QLabel, QPushButton, QSlider, QToolButton,
    QTreeView, QVBoxLayout,
)

from .theme import COLORS


@lru_cache(maxsize=4)
def _spectrum_bins(rate):
    # Logarithmic bands with unique FFT bins even at low frequencies.
    window = np.hanning(4096).astype(np.float32)
    frequencies = np.geomspace(30, min(rate / 2, 20000), 81)
    edges = np.unique(np.maximum(1, np.rint(frequencies * len(window) / rate).astype(int)))
    return window, edges


def spectrum_levels(samples, rate, position_ms):
    window, edges = _spectrum_bins(rate)
    start = max(0, round(position_ms * rate / 1000) - len(window) // 2)
    block = samples[start:start + len(window)]
    if block.ndim == 1:
        block = block[:, None]
    # Measure both channels separately so opposite phases cannot cancel.
    transform = np.fft.rfft(block * window[:len(block), None], n=len(window), axis=0)
    magnitude = np.max(np.abs(transform[:edges[-1]]), axis=1) * (4 / len(window))
    peaks = np.maximum.reduceat(magnitude, edges[:-1])
    return np.clip(1 + np.log10(np.maximum(peaks, 1e-4)) / 3.6, 0, 1)


class ListeningProgress(QSlider):
    seek = Signal(int)

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setAccessibleName("歌曲进度")
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(46)
        self.wave = None
        self.levels = None
        self._bar_layer = None
        self._bar_layer_key = None
        self._hover_ms = None
        self.setRange(0, 0)
        self.setSingleStep(5000)
        self.setPageStep(15000)

    def sync(self, current, duration, wave):
        if wave is not self.wave:
            self.wave = wave
            self._bar_layer = None
            self.update()
        self.setRange(0, duration)
        if not self.isSliderDown():
            self.setValue(current)

    def show_spectrum(self, samples, rate, position_ms):
        levels = spectrum_levels(samples, rate, position_ms)
        if self.levels is not None and len(self.levels) == len(levels):
            levels = np.maximum(levels, self.levels * 0.75)
        self.levels = levels
        self._bar_layer = None
        self.update()

    def clear_spectrum(self):
        if self.levels is not None:
            self.levels = None
            self._bar_layer = None
            self.update()

    def resizeEvent(self, event):
        self._bar_layer = None
        super().resizeEvent(event)

    def position(self, event):
        ratio = (event.position().x() - 6) / max(1, self.width() - 12)
        return round(self.maximum() * min(1, max(0, ratio)))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.maximum():
            self.setSliderDown(True)
            self.mouseMoveEvent(event)

    def mouseMoveEvent(self, event):
        self._hover_ms = self.position(event) if self.maximum() else None
        if self.isSliderDown() and self._hover_ms is not None:
            self.setValue(self._hover_ms)
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isSliderDown():
            position = self.position(event)
            self.setValue(position)
            self.cancel_scrub()
            self.seek.emit(position)

    def cancel_scrub(self):
        self._hover_ms = None
        self.setSliderDown(False)
        self.update()

    def leaveEvent(self, event):
        self._hover_ms = None
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self.cancel_scrub()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        before = self.value()
        super().keyPressEvent(event)
        if before != self.value():
            self.seek.emit(self.value())

    def wheelEvent(self, event):
        event.ignore()

    def _wave_layer(self):
        dpr = self.devicePixelRatioF()
        color = QColor(COLORS["accent"] if self.levels is not None else COLORS["text"])
        key = (dpr, color.rgba())
        if self._bar_layer is not None and self._bar_layer_key == key:
            return self._bar_layer

        width = max(1, self.width() - 12)
        y = self.height() - 7
        bars = []
        if self.levels is not None and len(self.levels):
            step = width / len(self.levels)
            for index, level in enumerate(self.levels):
                pos = 6 + step * (index + 0.5)
                bars.append(QLineF(pos, y - 11, pos, y - 12 - float(level) * 22))
            color.setAlpha(165)
            thickness = min(step * 0.52, 6)
        else:
            count = max(1, width // 7)
            for i in range(count):
                start = i * self.wave.bins // count
                stop = max(start + 1, (i + 1) * self.wave.bins // count)
                peak = max(self.wave.maximum[start:stop].max(), -self.wave.minimum[start:stop].min())
                pos = 6 + width * (i + 0.5) / count
                bars.append(QLineF(pos, y - 10, pos, y - 11 - min(1, float(peak)) * 23))
            color.setAlpha(92)
            thickness = 3

        layer = QPixmap(self.size() * dpr)
        layer.setDevicePixelRatio(dpr)
        layer.fill(Qt.transparent)
        painter = QPainter(layer)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(color, thickness, Qt.SolidLine, Qt.RoundCap))
        painter.drawLines(bars)
        painter.end()
        self._bar_layer = layer
        self._bar_layer_key = key
        return layer

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        width = max(1, self.width() - 12)
        y = self.height() - 7
        x = 6 + width * self.value() / max(1, self.maximum())
        if (self.levels is not None and len(self.levels)) or (self.wave is not None and self.wave.bins):
            painter.drawPixmap(0, 0, self._wave_layer())
        ink = QColor(COLORS["text"])
        ink.setAlpha(56)
        thick = 4 if self.underMouse() or self.hasFocus() else 2
        painter.setPen(QPen(ink, thick, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(6, y, 6 + width, y)
        ink.setAlpha(220)
        painter.setPen(QPen(ink, thick, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(6, y), QPointF(x, y))
        if self.underMouse() or self.isSliderDown() or self.hasFocus():
            painter.setBrush(ink)
            painter.drawEllipse(QPointF(x, y), 3.5, 3.5)
        preview = self.value() if self.isSliderDown() else self._hover_ms
        if preview is not None and self.maximum():
            preview = min(preview, self.maximum())
            seconds = preview // 1000
            text = f"{seconds//60:02}:{seconds%60:02}"
            badge_width = painter.fontMetrics().horizontalAdvance(text) + 14
            center = 6 + width * preview / self.maximum()
            left = max(0, min(self.width() - badge_width, center - badge_width / 2))
            badge = QRectF(left, 2, badge_width, painter.fontMetrics().height() + 4)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(COLORS["panel"]))
            painter.drawRoundedRect(badge, 6, 6)
            painter.setPen(QColor(COLORS["text"]))
            painter.drawText(badge, Qt.AlignCenter, text)
        painter.end()


class ListeningIcon(QToolButton):
    def __init__(self, kind, title):
        super().__init__()
        self.kind = kind
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(38, 38)
        self.setFocusPolicy(Qt.StrongFocus)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(19, 19)
        ink = QColor(COLORS["text"])
        if self.underMouse() or self.hasFocus():
            ink.setAlpha(36)
            painter.setBrush(ink)
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPointF(), 18, 18)
            ink.setAlpha(255)
        painter.setPen(QPen(ink, 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        if self.isDown():
            painter.scale(0.9, 0.9)
        if self.kind in ("loop_list", "loop_one"):
            painter.drawRoundedRect(QRectF(-10, -7, 20, 14), 5, 5)
            for _ in range(2):
                painter.drawLine(1, -10, 4, -7)
                painter.drawLine(4, -7, 1, -4)
                painter.rotate(180)
            if self.kind == "loop_one":
                painter.drawLine(-2, -1, 0, -3)
                painter.drawLine(0, -3, 0, 3)
        elif self.kind == "sequential":
            for y in (-6, 0, 6):
                painter.drawLine(-10, y, 1, y)
            painter.drawLine(6, -2, 10, 2)
            painter.drawLine(10, 2, 6, 6)
        elif self.kind == "shuffle":
            for side in (-1, 1):
                y = side * 6
                path = QPainterPath(QPointF(-10, -y))
                path.cubicTo(0, -y, -2, y, 9, y)
                painter.drawPath(path)
                painter.drawLine(6, y - 3, 9, y)
                painter.drawLine(6, y + 3, 9, y)
        elif self.kind == "queue":
            for y in (-6, 0, 6):
                painter.drawLine(-5, y, 10, y)
                painter.drawPoint(-10, y)
        elif self.kind == "settings":
            for x, y in ((-3, -6), (4, 0), (-5, 6)):
                painter.drawLine(-10, y, x-2, y)
                painter.drawLine(x+2, y, 10, y)
                painter.drawEllipse(QPointF(x, y), 2, 2)
        else:
            path = QPainterPath()
            path.moveTo(-10, -3)
            for x, y in ((-6, -3), (-1, -8), (-1, 8), (-6, 3), (-10, 3)):
                path.lineTo(x, y)
            path.closeSubpath()
            painter.drawPath(path)
            if self.isChecked():
                painter.drawLine(4, -3, 10, 3)
                painter.drawLine(4, 3, 10, -3)
            else:
                for radius in (5, 9):
                    painter.drawArc(1-radius, -radius, radius*2, radius*2, -45*16, 90*16)
        painter.end()


class ListeningQueueModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.tracks = []
        self.current = -1

    def replace(self, tracks, current):
        self.beginResetModel()
        self.tracks = tracks
        self.current = current
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.tracks)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 4

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, column = index.row(), index.column()
        track = self.tracks[row]
        if role == Qt.DisplayRole:
            if column == 0:
                return "▶" if row == self.current else str(row + 1)
            if column == 1:
                return track.title
            if column == 2:
                return track.artist
            seconds = track.duration_ms // 1000
            return f"{seconds // 60:02}:{seconds % 60:02}"
        if role == Qt.ToolTipRole and column in (1, 2):
            return track.title if column == 1 else track.artist
        if role == Qt.TextAlignmentRole and column == 0:
            return Qt.AlignCenter
        if role == Qt.ForegroundRole and column != 1:
            return QColor(COLORS["text_muted"])
        if role == Qt.UserRole:
            return track.id
        return None


class ListeningQueue(QFrame):
    chosen = Signal(int)

    def __init__(self, parent, anchor):
        super().__init__(parent)
        self.anchor = anchor
        self.setObjectName("ListeningQueue")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 18, 14, 12)
        layout.setSpacing(12)
        self.heading = QLabel()
        header_row = QHBoxLayout()
        header_row.addWidget(self.heading, 1)
        self.reshuffle = QPushButton("重新随机")
        self.reshuffle.setCursor(Qt.PointingHandCursor)
        header_row.addWidget(self.reshuffle)
        layout.addLayout(header_row)
        self.rows = QTreeView()
        self.rows.setModel(ListeningQueueModel(self.rows))
        self.rows.setAccessibleName("播放列表")
        self.rows.setHeaderHidden(True)
        self.rows.setRootIsDecorated(False)
        self.rows.setUniformRowHeights(True)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.setCursor(Qt.PointingHandCursor)
        header = self.rows.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.rows.setColumnWidth(0, 42)
        self.rows.setColumnWidth(2, 104)
        self.rows.setColumnWidth(3, 68)
        layout.addWidget(self.rows)
        self.rows.clicked.connect(self.activate)
        self.rows.activated.connect(self.activate)
        self.motion = QPropertyAnimation(self, b"pos", self)
        self.motion.finished.connect(self._finish_motion)
        self._animate = False
        self._closing = False
        self._rest_position = QPoint()
        self.hide()

    def activate(self, index):
        if self.isVisible() and not self._closing:
            self.dismiss()
            self.chosen.emit(index.row())

    def populate(self, tracks, current):
        self.heading.setText(f"  播放列表   ·   {len(tracks)} 首" if tracks else "  播放列表为空")
        self.reshuffle.setEnabled(len(tracks) > 1)
        model = self.rows.model()
        model.replace(tracks, current)
        selected = model.index(current, 0)
        if selected.isValid():
            self.rows.setCurrentIndex(selected)
            self.rows.scrollTo(selected, QTreeView.PositionAtCenter)

    def open_queue(self, tracks, current, animate):
        if self._closing:
            self._closing = False
            self._slide(self.pos(), self._rest_position, 125, QEasingCurve.OutCubic)
            return
        self._animate = animate
        self.setStyleSheet(f"""
            #ListeningQueue {{ background: {COLORS['panel']}; border: 1px solid {COLORS['border']}; border-radius: 18px; }}
            #ListeningQueue QLabel {{ font-size: 17px; font-weight: 600; color: {COLORS['text']}; background: transparent; }}
            #ListeningQueue QTreeView {{ background: transparent; color: {COLORS['text']}; border: none; outline: none; }}
            #ListeningQueue QTreeView::item {{ height: 44px; border: none; }}
            #ListeningQueue QTreeView::item:hover {{ background: {COLORS['border']}; }}
            #ListeningQueue QTreeView::item:selected {{ background: {COLORS['accent']}; color: {COLORS['accent_text']}; }}
        """)
        point = self.anchor.mapTo(self.parentWidget(), QPoint(self.anchor.width(), -14))
        self.resize(min(460, point.x() - 12), min(point.y() - 20, 102 + 44 * min(10, max(1, len(tracks)))))
        end = self._rest_position = point - QPoint(self.width(), self.height())
        start = end + QPoint(0, 18) if animate else end
        self.move(start)
        self.populate(tracks, current)
        self.show()
        self.raise_()
        self.rows.setFocus()
        QApplication.instance().installEventFilter(self)
        if animate:
            self._slide(start, end, 185, QEasingCurve.OutCubic)

    def dismiss(self):
        if not self._animate:
            self.hide()
        elif not self._closing:
            self._closing = True
            self._slide(self.pos(), self._rest_position + QPoint(0, 18), 140, QEasingCurve.InCubic)

    def _slide(self, start, end, duration, easing):
        self.motion.stop()
        self.motion.setDuration(duration)
        self.motion.setEasingCurve(easing)
        self.motion.setStartValue(start)
        self.motion.setEndValue(end)
        self.motion.start()

    def _finish_motion(self):
        if self._closing:
            self.hide()

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self.motion.stop()
        self._closing = False
        super().hideEvent(event)

    def toggle_close(self):
        if self.isVisible() and not self._closing:
            self.dismiss()
            return True
        return False

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.dismiss()
            self.anchor.setFocus()
            return True
        if kind == QEvent.MouseButtonPress:
            point = event.globalPosition().toPoint()
            if not any(w.rect().contains(w.mapFromGlobal(point)) for w in (self, self.anchor)):
                self.dismiss()
        if obj is self.parentWidget() and kind in (QEvent.Resize, QEvent.WindowDeactivate):
            self.hide()
        return False
