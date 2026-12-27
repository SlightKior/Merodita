"""Paint-only motion helpers."""
from PySide6.QtCore import QEasingCurve, QPoint, Qt, QVariantAnimation
from PySide6.QtGui import QPainter, QPixmap


class PaintAnimation(QVariantAnimation):
    def __init__(self, widget):
        super().__init__(widget)
        self.widget = widget
        self.valueChanged.connect(lambda _: widget.update())
        self.setEasingCurve(QEasingCurve.Type.InOutSine)

    def run(self, duration, keyframes):
        self.stop()
        self.setDuration(duration)
        self.setKeyValues(keyframes)
        self.start()

    def scale(self):
        return float(self.currentValue()) if self.state() == self.State.Running else 1.0


class PaintFade(PaintAnimation):
    def __init__(self, widget, duration):
        super().__init__(widget)
        self.fade_duration_ms = duration
        self.previous = None
        self.finished.connect(self.clear)

    def capture(self, paint):
        ratio = self.widget.devicePixelRatioF()
        pixmap = QPixmap(round(self.widget.width()*ratio), round(self.widget.height()*ratio))
        if pixmap.isNull():
            self.clear()
            return
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        paint(painter)
        self.draw(painter)
        painter.end()
        self.previous = pixmap

    def begin(self):
        if self.previous is not None:
            self.run(self.fade_duration_ms, [(0.0, 1.0), (1.0, 0.0)])

    def draw(self, painter):
        if self.previous is None or self.previous.deviceIndependentSize().toSize() != self.widget.size():
            return
        painter.save()
        painter.setOpacity(float(self.currentValue() or 0.0))
        painter.drawPixmap(QPoint(), self.previous)
        painter.restore()

    def clear(self):
        self.stop()
        self.previous = None
        self.widget.update()
