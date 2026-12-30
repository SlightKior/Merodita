"""Paint-only motion helpers."""
from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, Qt, QVariantAnimation
from PySide6.QtGui import QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QWidget


def capture_content(widget):
    """Render child content onto a transparent, device-scaled canvas."""
    ratio = widget.devicePixelRatioF()
    pixmap = QPixmap(round(widget.width() * ratio), round(widget.height() * ratio))
    if not pixmap.isNull():
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        widget.render(pixmap, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    return pixmap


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


class SurfaceTransition(QWidget):
    """Dissolve an outgoing surface over the live destination."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.animation = QVariantAnimation(self)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._update_frame)
        self.animation.finished.connect(self.clear)
        self.pixmap = QPixmap()
        self.direction = 0
        self.hide()

    def _update_frame(self, _value):
        self.update()

    def dissolve(self, geometry, pixmap, *, direction=0, duration=190):
        if pixmap.isNull() or geometry.isEmpty():
            self.clear()
            return
        self.setGeometry(geometry)
        self.pixmap = pixmap
        self.direction = direction
        self.play(0, 1, duration)

    def play(self, start, end, duration):
        self.animation.stop()
        self.animation.setStartValue(float(start))
        self.animation.setEndValue(float(end))
        self.animation.setDuration(duration)
        self.raise_()
        self.show()
        self.animation.start()

    def clear(self):
        self.animation.stop()
        self.hide()
        self.pixmap = QPixmap()

    def paintEvent(self, event):
        if self.pixmap.isNull():
            return
        progress = float(self.animation.currentValue())
        painter = QPainter(self)
        painter.setOpacity(1 - progress)
        painter.drawPixmap(round(self.direction * progress), 0, self.pixmap)


class StackTransition(SurfaceTransition):
    """Animate the content of a tab widget or stacked widget."""

    def __init__(self, stack, enabled):
        super().__init__(stack)
        self.stack = stack
        self.enabled = enabled
        self.previous = stack.currentWidget()
        stack.currentChanged.connect(self._change_page)
        stack.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Hide, QEvent.Type.Resize) and self.isVisible():
            self.clear()
        return super().eventFilter(watched, event)

    def _change_page(self, _index):
        outgoing, self.previous = self.previous, self.stack.currentWidget()
        if outgoing is None or self.previous is None or outgoing is self.previous:
            return
        if not (self.stack.isVisible() and self.enabled()):
            self.clear()
            return
        geometry = QRect(outgoing.mapTo(self.stack, QPoint()), outgoing.size())
        self.dissolve(geometry, capture_content(outgoing), duration=155)


class SidebarTransition(SurfaceTransition):
    """Move the clipped panel and the live center on one animation clock."""

    def __init__(self, parent, center):
        super().__init__(parent)
        self.center = center
        self.animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.ends = ()
        self.panel_width = 0

    def capture(self, closed, opened, panel, left):
        self.ends = (closed, opened)
        self.pixmap = panel
        self.panel_width = panel.deviceIndependentSize().toSize().width()
        self.direction = -1 if left else 1

    def clear(self):
        super().clear()
        self.ends = ()

    def center_rect(self, progress):
        closed, opened = self.ends
        x = round(closed.x() + (opened.x() - closed.x()) * progress)
        right = round(closed.x() + closed.width() + (
            opened.x() + opened.width() - closed.x() - closed.width()
        ) * progress)
        return QRect(x, closed.y(), right - x, closed.height())

    def panel_rect(self, center):
        x = center.x() - self.panel_width if self.direction < 0 else center.right() + 1
        return QRect(x, center.y(), self.panel_width, center.height())

    def _update_frame(self, value):
        if self.ends:
            center = self.center_rect(value)
            self.center.setGeometry(center)
            self.setGeometry(self.panel_rect(center))

    def paintEvent(self, event):
        if not self.pixmap.isNull():
            painter = QPainter(self)
            painter.drawPixmap(QPoint(), self.pixmap)
