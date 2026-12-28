"""Interface motion settings and a self-contained preview."""
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QBoxLayout, QCheckBox, QComboBox, QFormLayout, QPushButton, QVBoxLayout, QWidget

from .cover_motion import CoverMotionOverlay, CoverMotionPlan, MOTION_STYLES, motion_channels
from .motion_preferences import MotionPreferences
from .theme import COLORS, style_combo_popup


class MotionPreview(QWidget):
    def __init__(self, cover):
        super().__init__()
        self.setMinimumHeight(235)
        self.setMaximumWidth(1100)
        self.cover = cover
        self.overlay = CoverMotionOverlay(self)
        self.endpoint = 0
        self.scene = None
        self.overlay.finished.connect(self._finish)

    def _finish(self, endpoint):
        self.endpoint = endpoint
        self.update()

    def _scene(self, style):
        width, height = self.width(), self.height()
        cover = self.cover
        if cover is None or cover.isNull():
            cover = QPixmap(192, 192)
            gradient = QLinearGradient(0, 0, 192, 192)
            gradient.setColorAt(0, QColor(COLORS["accent"]))
            gradient.setColorAt(1, QColor(COLORS["topbar"]))
            painter = QPainter(cover)
            painter.fillRect(cover.rect(), gradient)
            painter.setPen(QColor(COLORS["accent_text"]))
            painter.setFont(QFont("Segoe UI Symbol", 55))
            painter.drawText(cover.rect(), Qt.AlignmentFlag.AlignCenter, "♫")
            painter.end()
        backdrop = QPixmap(self.size())
        backdrop.fill(QColor(COLORS["topbar"]))
        background = QPixmap(self.size())
        background.fill(QColor(COLORS["topbar"]))
        painter = QPainter(background)
        painter.setOpacity(0.26)
        painter.drawPixmap(QRectF(background.rect()), cover, QRectF(cover.rect()))
        painter.end()
        album = QPixmap(self.size())
        album.fill(Qt.GlobalColor.transparent)
        foreground = QPixmap(self.size())
        foreground.fill(Qt.GlobalColor.transparent)
        painter = QPainter(foreground)
        painter.setPen(QColor(COLORS["text"]))
        painter.drawText(QRectF(width*.49, 0, width*.47, height), Qt.AlignmentFlag.AlignVCenter,
                         "走过城市的灯火\n\n听见夜色慢慢落下")
        painter.end()
        size = min(height*.75, width*.32)
        return CoverMotionPlan(
            mode="standard", window_size=self.size(), region=self.rect(),
            backdrop=backdrop, album_layer=album, album_origin=QPoint(), cover=cover,
            cover_from=QRectF((width-size)/2, (height-size)/2, size, size),
            cover_to=QRectF(width*.09, (height-size)/2, size, size),
            cover_from_radius=17, cover_to_radius=10,
            lyrics_fg=foreground, lyrics_fg_origin=QPoint(),
            lyrics_bg=background, lyrics_bg_origin=QPoint(), style=style,
        )

    def play(self, style):
        if self.overlay.active and self.overlay.plan.style == style:
            self.overlay.retarget(1 - self.overlay.target_endpoint)
            return
        self.overlay.cancel()
        self.scene = self._scene(style)
        self.overlay.start(self.scene, 1 - self.endpoint)

    def hideEvent(self, event):
        self.overlay.cancel()
        self.scene = None
        self.endpoint = 0
        super().hideEvent(event)

    def resizeEvent(self, event):
        self.overlay.cancel()
        self.scene = None
        super().resizeEvent(event)

    def paintEvent(self, event):
        if self.scene is None:
            self.scene = self._scene("sheen")
        painter = QPainter(self)
        self.overlay._draw(painter, self.scene,
                           motion_channels("standard", self.endpoint, self.scene.style))
        painter.end()


class MotionSettingsPage(QWidget):
    def __init__(self, preferences, cover):
        super().__init__()
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)
        self.body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.body.setSpacing(24)
        layout.addLayout(self.body, 1)
        controls = QVBoxLayout()
        controls.addLayout(form)
        controls.addStretch()
        self.body.addLayout(controls)
        self.enabled = QCheckBox("启用界面动画")
        self.style = QComboBox()
        self.style.setMaximumWidth(260)
        for key, (label, _) in MOTION_STYLES.items():
            self.style.addItem(label, key)
        style_combo_popup(self.style)
        self.style.setCurrentIndex(self.style.findData(preferences.style))
        self.track_fade = QCheckBox("切歌渐变")
        self.favorite = QCheckBox("收藏动画")
        self.play_feedback = QCheckBox("播放按钮反馈")
        self.enabled.setChecked(preferences.enabled)
        form.addRow(self.enabled)
        form.addRow("封面切换动画", self.style)
        for control, checked in ((self.track_fade, preferences.track_fade),
                                 (self.favorite, preferences.favorite),
                                 (self.play_feedback, preferences.play)):
            control.setChecked(checked)
            control.setEnabled(preferences.enabled)
            self.enabled.toggled.connect(control.setEnabled)
            form.addRow(control)
        self.preview = MotionPreview(cover)
        button = QPushButton("预览动画")
        button.clicked.connect(lambda: self.preview.play(self.style.currentData()))
        preview_layout = QVBoxLayout()
        preview_layout.addWidget(self.preview)
        preview_layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.body.addLayout(preview_layout, 1)
        layout.setSpacing(18)

    def resizeEvent(self, event):
        direction = (QBoxLayout.Direction.LeftToRight if event.size().width() >= 740
                     else QBoxLayout.Direction.TopToBottom)
        self.body.setDirection(direction)
        super().resizeEvent(event)

    def values(self):
        return MotionPreferences(self.enabled.isChecked(), self.style.currentData(),
                                 self.track_fade.isChecked(), self.favorite.isChecked(),
                                 self.play_feedback.isChecked())
