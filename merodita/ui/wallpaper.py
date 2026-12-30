"""Shared canvas for the player, transition snapshots and appearance editor."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import logging
import math
import time
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QImage, QImageReader, QLinearGradient, QMovie, QPainter, QRadialGradient
from PySide6.QtWidgets import QWidget

from ..paths import package_asset
from .micro_motion import PaintFade
from .theme import COLORS, is_light_theme

PALETTES = {
    "初见": ("#8baddc", "#e2abd4", "#81dcd6"),
    "极夜": ("#172342", "#543980", "#1f507a"),
    "极光": ("#268da4", "#7453c9", "#42dcbc"),
    "樱雾": ("#f49aab", "#f5cbba", "#cc94d0"),
    "落日": ("#dc584b", "#f8b055", "#702e67"),
    "深海": ("#0d3866", "#167984", "#468dd7"),
    "月白": ("#b5c2d4", "#d8d9e3", "#a3b9ce"),
    "黑曜": ("#171927", "#494657", "#252f40"),
    "随乐": ("#606da9", "#a77cab", "#409ea4"),
}
MODES = {"theme": "主题渐变", "cover": "封面柔映", "flow": "动态流体",
         "river": "凭栏静听滔滔水",
         "image": "本地图片", "movie": "动态图片", "video": "循环视频"}
MEDIA = ("image", "movie", "video")
ANIMATED = ("flow", "movie", "video", "river")


@dataclass(frozen=True)
class Appearance:
    mode: str = "flow"
    palette: str = "初见"
    path: str = ""
    zoom: int = 100
    x: int = 50
    y: int = 50
    blur: int = 0
    veil: int = 48
    panels: int = 74
    fps: int = 24
    speed: int = 100
    motion: str = "soft"
    align: str = "auto"
    size: int = 100
    spacing: int = 100
    reflection: bool = True
    waveform: bool = True
    spectrum: bool = False
    fit: bool = False
    pause: bool = False
    contrast: bool = True
    brightness: int = 100
    saturation: int = 100
    dim: int = 100
    translation: int = 64
    anchor: int = 50
    pace: int = 100
    font: str = ""
    weight: int = 590
    auto_dim: bool = True

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            return cls()
        options = dict(mode=MODES, palette=PALETTES, fps=(15, 24, 30, 60),
                       motion=("soft", "lively", "simple"), align=("auto", "left", "center", "right"))
        ranges = dict(zoom=(100, 400), x=(0, 100), y=(0, 100), blur=(0, 100),
                      veil=(15, 95), panels=(35, 100), speed=(25, 200),
                      size=(70, 150), spacing=(50, 180), dim=(45, 150), translation=(45, 100),
                      brightness=(40, 160), saturation=(0, 180), anchor=(30, 70), pace=(60, 160), weight=(400, 750))
        values = {}
        for key, default in asdict(cls()).items():
            value = raw.get(key)
            if type(value) is not type(default):
                continue
            if key in options and value not in options[key]:
                continue
            if key in ranges:
                low, high = ranges[key]
                value = min(high, max(low, value))
            values[key] = value
        return cls(**values)

    @classmethod
    def load(cls, settings):
        try:
            return cls.parse(json.loads(settings.value("beaute/appearance", "{}")))
        except (ValueError, TypeError):
            return cls()

    def save(self, settings):
        settings.setValue("beaute/appearance", json.dumps(asdict(self), ensure_ascii=False))


def cover_colors(image):
    if image.isNull():
        return PALETTES["随乐"]
    sample = image.scaled(3, 3, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return tuple(sample.pixelColor(x, y).name() for x, y in ((0, 0), (2, 1), (1, 2)))


class Wallpaper(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.options = Appearance()
        self.cover = QImage()
        self.source = QImage()
        self.original = QImage()
        self.frame = QImage()
        self.video = self.movie = None
        self.video_frame_pending = False
        self.error = ""
        self.phase = 0.0
        self.river = None
        self.river_seconds = 0.0
        self.last_tick = 0.0
        self.playing = False
        self.motion_enabled = True
        self.colors = PALETTES["初见"]
        self.suspended = False
        self.picker_open = False
        self.transition_active = False
        self.lyrics_scrolling = False
        self.scrubbing = False
        self._scroll_idle = QTimer(self)
        self._scroll_idle.setSingleShot(True)
        self._scroll_idle.setInterval(100)
        self._scroll_idle.timeout.connect(self.sync)
        self.fade = PaintFade(self, 950)
        self.protection = 0.0
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.tick)
        self.setAttribute(Qt.WA_OpaquePaintEvent)

    def configure(self, options, cover=None):
        old = self.options
        self.options = options
        if cover is not None:
            self.cover = cover.toImage() if not cover.isNull() else QImage()
        self.colors = cover_colors(self.cover) if options.palette == "随乐" else PALETTES[options.palette]
        reload_media = old.mode != options.mode or (
            options.mode in MEDIA and (old.path != options.path or bool(self.error))
        )
        if reload_media:
            self.release()
            self.error = ""
            self.source = QImage()
            if options.mode == "river":
                self.river_seconds = 0.0
                try:
                    from .river import RiverScene
                    self.river = RiverScene()
                except (ImportError, OSError, RuntimeError):
                    self.river_fallback()
            elif options.mode in MEDIA:
                self.load_media()
        if options.mode == "image" and not self.source.isNull():
            if reload_media or (old.brightness, old.saturation) != (options.brightness, options.saturation):
                self.source = self.original
                if options.brightness != 100 or options.saturation != 100:
                    from PIL import ImageEnhance, ImageQt
                    image = ImageQt.fromqimage(self.original)
                    image = ImageEnhance.Color(image).enhance(options.saturation / 100)
                    image = ImageEnhance.Brightness(image).enhance(options.brightness / 100)
                    self.source = ImageQt.toqimage(image).copy()
        if self.movie:
            self.movie.setSpeed(options.speed)
        if self.video:
            self.video.setPlaybackRate(options.speed / 100)
        self.frame = QImage()
        self.sync()
        self.update()

    def set_cover(self, cover):
        image = cover.toImage() if cover is not None else QImage()
        if image.cacheKey() == self.cover.cacheKey():
            return
        self.cover = image
        self.configure(self.options)

    def load_media(self):
        path = self.options.path
        if not path or "\x00" in path or path.startswith(("\\\\", "//")) or not Path(path).is_file():
            self.fail("壁纸文件不可用，已使用主题渐变")
            return
        if self.options.mode == "video":
            try:
                from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
                self.video = QMediaPlayer(self)
                self.sink = QVideoSink(self.video)
                self.video.setVideoSink(self.sink)
                self.sink.videoFrameChanged.connect(self.first_frame)
                self.video_frame_pending = True
                self.video.setLoops(QMediaPlayer.Infinite)
                self.video.errorOccurred.connect(self.video_error)
                self.video.setSource(QUrl.fromLocalFile(str(Path(path).resolve())))
            except (ImportError, RuntimeError):
                self.fail("视频组件不可用")
            return
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        if reader.size().isValid() and max(reader.size().width(), reader.size().height()) > 4096:
            reader.setScaledSize(reader.size().scaled(4096, 4096, Qt.KeepAspectRatio))
        self.source = reader.read()
        if self.options.mode == "image":
            self.original = self.source
        if self.source.isNull():
            self.fail("图片解码失败，已使用主题渐变")
        elif self.options.mode == "movie":
            self.movie = QMovie(path, parent=self)
            self.movie.setScaledSize(self.source.size().scaled(1600, 1000, Qt.KeepAspectRatio))
            self.movie.finished.connect(self.restart_movie)

    def first_frame(self, frame):
        if self.video_frame_pending and self.sender() is self.sink and frame.isValid():
            self.video_frame_pending = False
            self.source = frame.toImage()
            self.frame = QImage()
            self.update()
            self.sync()

    def restart_movie(self):
        if self.movie and self.sender() is self.movie and self.clock.isActive():
            self.movie.start()

    def video_error(self, *_):
        if self.sender() is self.video:
            self.fail("无法播放视频，已使用主题渐变")

    def fail(self, message):
        self.error = message
        self.video_frame_pending = False
        self.source = self.frame = QImage()
        self.clock.stop()
        self.update()

    def river_fallback(self):
        logging.exception("无法渲染凭栏静听滔滔水")
        self.release()
        self.source = QImage(str(package_asset("river/photo.png")))
        self.error = "动态背景不可用，已使用静态画面"

    def release(self):
        if self.river:
            self.river.close()
            self.river = None
        self.video_frame_pending = False
        self.clock.stop()
        for decoder in (self.movie, self.video):
            if decoder:
                decoder.stop()
                if decoder is self.video:
                    decoder.setSource(QUrl())
                else:
                    decoder.setFileName("")
                decoder.deleteLater()
        self.movie = self.video = None
        self.original = QImage()
        self.fade.clear()

    def yield_to_scroll(self):
        was_scrolling = self._scroll_idle.isActive()
        self._scroll_idle.start()
        if not was_scrolling:
            self.sync()

    def set_lyrics_scrolling(self, scrolling):
        if self.lyrics_scrolling != scrolling:
            self.lyrics_scrolling = scrolling
            self.sync()

    def set_scrubbing(self, active):
        if self.scrubbing != active:
            self.scrubbing = active
            self.sync()

    def sync(self):
        visible = (not self.suspended and not self.picker_open and self.isVisible()
                   and not self.window().isMinimized() and not self.error)
        active = visible and self.motion_enabled and (self.playing or not self.options.pause)
        for decoder in (self.movie, self.video):
            if decoder:
                need_poster = (decoder is self.video and self.video_frame_pending and visible)
                if active or need_poster:
                    if decoder is self.video:
                        decoder.play()
                    elif decoder.state() == QMovie.MovieState.Paused:
                        decoder.setPaused(False)
                    elif decoder.state() == QMovie.MovieState.NotRunning:
                        decoder.start()
                else:
                    if decoder is self.movie:
                        decoder.setPaused(True)
                    else:
                        decoder.pause()
        paint_motion = active and not self.transition_active and not self._scroll_idle.isActive()
        # Keep the composed frame while moving text. Rendering a second animated
        # layer in the same backing-store update can exceed the frame budget.
        if paint_motion and not (self.lyrics_scrolling or self.scrubbing) and self.options.mode in ANIMATED:
            interval = round(1000 / self.options.fps)
            if not self.clock.isActive():
                self.last_tick = time.monotonic()
                self.clock.start(interval)
            elif self.clock.interval() != interval:
                self.clock.setInterval(interval)
        else:
            self.clock.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync()

    def hideEvent(self, event):
        self.clock.stop()
        self.fade.clear()
        if self.video:
            self.video.pause()
        if self.movie:
            self.movie.setPaused(True)
        super().hideEvent(event)

    def tick(self):
        if self.window().isMinimized():
            self.sync()
            return
        if self.river:
            now = time.monotonic()
            self.river_seconds += min(0.12, now - self.last_tick) * self.options.speed / 100
            self.last_tick = now
        elif self.video:
            frame = self.sink.videoFrame()
            if not frame.isValid():
                return
            self.source = frame.toImage()
        elif self.movie:
            self.source = self.movie.currentImage()
        else:
            self.phase += self.options.speed / (640 * self.options.fps)
        self.frame = QImage()
        self.update()

    def resizeEvent(self, event):
        self.frame = QImage()
        super().resizeEvent(event)

    def compose(self):
        opt = self.options
        image = self.cover if opt.mode == "cover" else self.source
        limit = 360 if opt.mode == "flow" else 2560
        if opt.mode == "cover":
            limit = 22
        elif opt.blur:
            limit = int(2048 / (1 + opt.blur * 0.65))
        size = self.size() * self.devicePixelRatioF()
        if max(size.width(), size.height()) > limit:
            size.scale(limit, limit, Qt.KeepAspectRatio)
        size = size.expandedTo(QSize(2, 2))
        if self.river:
            try:
                image = self.river.render(size, self.river_seconds)
            except RuntimeError:
                self.river_fallback()
                image = self.source
        self.frame = QImage(size, QImage.Format_RGB32)
        painter = QPainter(self.frame)
        rect = QRectF(self.frame.rect())
        w, h = rect.width(), rect.height()
        base = QLinearGradient(0, 0, w, h)
        base.setColorAt(0, QColor(COLORS["topbar"]))
        base.setColorAt(1, QColor(COLORS["sidebar_alt"]))
        painter.fillRect(rect, base)
        if opt.mode == "flow":
            for i, color in enumerate(self.colors):
                angle = self.phase + i * math.tau / 3
                x = w * (0.5 + 0.39 * math.cos(angle))
                y = h * (0.5 + 0.43 * math.sin(angle * 2))
                glow = QRadialGradient(x, y, max(w, h) * 0.79)
                glow.setColorAt(0, QColor(color))
                glow.setColorAt(1, Qt.transparent)
                painter.fillRect(rect, glow)
        elif not image.isNull():
            fit = opt.fit and opt.mode in MEDIA
            ratio = (min if fit else max)(w / image.width(), h / image.height())
            if opt.mode in MEDIA:
                ratio *= opt.zoom / 100
            width, height = image.width() * ratio, image.height() * ratio
            x, y = (opt.x, opt.y) if opt.mode in MEDIA else (50, 50)
            target = QRectF((w-width)*x/100, (h-height)*y/100, width, height)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawImage(target, image)
        if opt.mode != "theme":
            # Use a sparse luminance sample and smooth the correction on video.
            minimum = 0.0
            if opt.contrast:
                light = is_light_theme()
                samples = [self.frame.pixelColor(int(w*x/8), int(h*y/5)).lightnessF()
                           for x in range(1, 8) for y in range(1, 5)]
                risk = 1 - min(samples) if light else max(samples)
                minimum = max(0.0, 1 - (0.40 if light else 0.34) / max(0.01, risk))
            if opt.contrast and opt.mode in ANIMATED and self.protection > 0:
                minimum = self.protection * 0.9 + minimum * 0.1
            self.protection = minimum
            tint = QColor("#f7f9ff" if is_light_theme() else "#091224")
            tint.setAlphaF(max(opt.veil / 100, minimum))
            painter.fillRect(rect, tint)
        painter.end()

    def draw(self, painter):
        if self.frame.isNull():
            self.compose()
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(self.rect(), self.frame)

    def paintEvent(self, event):
        painter = QPainter(self)
        self.draw(painter)
        self.fade.draw(painter)
        painter.end()
