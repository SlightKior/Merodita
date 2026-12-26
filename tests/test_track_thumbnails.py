from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QThreadPool
from PySide6.QtWidgets import QApplication

from merodita.ui.track_thumbnails import TrackThumbnails, _thumbnail


def test_thumbnail_bounded_center_crop(tmp_path):
    source = tmp_path / "wide.png"
    image = Image.new("RGB", (600, 160), "red")
    image.paste("blue", (210, 0, 390, 160))
    image.save(source)
    result = _thumbnail(str(source))
    assert result.width() == result.height() == 120
    assert result.pixelColor(2, 2).blue() == 255
    assert _thumbnail(str(tmp_path / "missing.jpg")).isNull()


def test_thumbnail_missing_cover_fallback_and_replacement(tmp_path):
    app = QApplication.instance() or QApplication([])
    owner = QObject()
    loader = TrackThumbnails(owner)
    source = tmp_path / "default.png"
    missing = str(tmp_path / "missing.png")
    Image.new("RGB", (32, 32), "red").save(source)
    loader.reset(source)

    def settle():
        assert QThreadPool.globalInstance().waitForDone(3000)
        app.processEvents()

    assert loader.get(missing) is None
    settle()
    assert loader.get(missing) is None
    settle()
    assert loader.get(missing).pixelColor(0, 0).red() == 255
    loader.reset(source)  # same default when filtering or changing queue
    assert loader.get("") is not None
    Image.new("RGB", (32, 32), "blue").save(source)
    loader.reset(Path(str(source)))  # in-place replacement via settings
    assert loader.get("") is None
    settle()
    assert loader.get("").pixelColor(0, 0).blue() == 255
