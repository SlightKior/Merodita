"""Top-bar effect control: clickable status dot plus settings label in one rectangle."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QPushButton

from .theme import COLORS


class EffectButton(QPushButton):
    dot_clicked = Signal()

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text, parent)
        self._label = text
        self._active = False
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setMinimumHeight(34)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if active != self._active:
            self._active = active
            self.update()

    def sizeHint(self) -> QSize:
        width = self.fontMetrics().horizontalAdvance(self._label) + 48
        return QSize(max(96, width), 34)

    def _dot_center(self) -> QPointF:
        return QPointF(16.0, self.height() / 2.0)

    def _dot_hit(self, position: QPointF) -> bool:
        return (position - self._dot_center()).manhattanLength() <= 18.0

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._dot_hit(event.position()):
            self.setDown(False)
            self.dot_clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._active:
            fill = QColor(COLORS["border_light"])
        elif self._hovered:
            fill = QColor(COLORS["sidebar_alt"])
            fill.setAlpha(130)
        else:
            fill = QColor(0, 0, 0, 0)
        border = QColor(COLORS["accent"] if self._hovered else COLORS["border_light"])
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 8, 8)

        # Slightly larger clickable status dot at the left of the rectangle.
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#56D98D" if self._active else "#6C7A88"))
        center = self._dot_center()
        painter.drawEllipse(center, 6.2, 6.2)

        painter.setFont(self.font())
        painter.setPen(QColor(COLORS["text"]))
        text_rect = QRectF(31.0, 0.0, max(1.0, self.width() - 36.0), self.height())
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, self._label)
        painter.end()
