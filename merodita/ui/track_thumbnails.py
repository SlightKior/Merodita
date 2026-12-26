"""Bounded, demand-driven album thumbnails for the track list."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QImage, QImageReader


def _thumbnail(path: str) -> QImage:
    # A single 120px image covers a 40 logical pixel tile up to 300% scale.
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isEmpty():
        return QImage()
    side = min(size.width(), size.height())
    crop = min(side, 120)
    # Don't request an unbounded intermediate for very wide artwork.
    if side > 120 or max(size.width(), size.height()) > 512:
        size.scale(QSize(crop, crop), Qt.KeepAspectRatioByExpanding)
        if max(size.width(), size.height()) > 512:
            size.scale(QSize(512, 512), Qt.KeepAspectRatio)
        if size.isEmpty():
            return QImage()
        reader.setScaledSize(size)
    image = reader.read()
    if image.isNull():
        return image
    side = min(image.width(), image.height(), crop)
    return image.copy((image.width() - side) // 2, (image.height() - side) // 2, side, side)


class _Result(QObject):
    ready = Signal(str, int, QImage)


class _Decode(QRunnable):
    def __init__(self, path: str, generation: int, result: _Result) -> None:
        super().__init__()
        self.path = path
        self.generation = generation
        self.result = result

    def run(self) -> None:
        try:
            image = _thumbnail(self.path)
        except (ValueError, RuntimeError, OSError, OverflowError):
            image = QImage()
        self.result.ready.emit(self.path, self.generation, image)


class TrackThumbnails(QObject):
    changed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._images: OrderedDict[str, QImage] = OrderedDict()
        self._pending: OrderedDict[str, None] = OrderedDict()
        self._active = ""
        self._generation = 0
        self._fallback = ""
        self._fallback_source: Path | None = None
        # Keep one GUI-owned signal bridge, not one QObject destroyed by each pool task.
        self._result = _Result()
        self._result.ready.connect(self._finish, Qt.QueuedConnection)

    def reset(self, fallback: Path | None) -> None:
        # Normal covers have content-addressed filenames. The editable default
        # is replaced in place; discard it and any old failed reads on rebuild.
        self._pending.clear()
        if fallback is not self._fallback_source:
            self._generation += 1
            self._fallback_source = fallback
            self._fallback = str(fallback or "")
            self._images.pop(self._fallback, None)
        for key in list(self._images):
            if self._images[key].isNull():
                del self._images[key]

    def get(self, path: str) -> QImage | None:
        path = path or self._fallback
        if not path:
            return None
        image = self._images.get(path)
        if image is not None:
            self._images.move_to_end(path)
            if not image.isNull():
                return image
            return self.get(self._fallback) if path != self._fallback else None
        if path != self._active:
            self._pending[path] = None
            self._pending.move_to_end(path)
            if len(self._pending) > 32:
                self._pending.popitem(last=False)
            self._start_next()
        return None

    def _start_next(self) -> None:
        if self._active or not self._pending:
            return
        self._active, _ = self._pending.popitem()
        task = _Decode(self._active, self._generation, self._result)
        QThreadPool.globalInstance().start(task, -1)

    @Slot(str, int, QImage)
    def _finish(self, path: str, generation: int, image: QImage) -> None:
        self._active = ""
        if generation == self._generation:
            self._images[path] = image
            if len(self._images) > 128:
                self._images.popitem(last=False)
        self.changed.emit()
        self._start_next()
