from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from merodita.models import Headphone, Photo, Track
from merodita.ui.pick_dialogs import HeadphonePickerDialog, SongPickerDialog
from merodita.ui.wallpaper import Appearance
from test_cover_motion_441 import _app, _close, _wait, _window


def test_song_picker_restores_current_track_and_filters_large_library():
    app = _app()
    tracks = [
        Track(i, f"{i}.wav", f"曲目 {i:05}", "演示歌手", "专辑", 120_000)
        for i in range(1, 10001)
    ]
    dialog = SongPickerDialog(None, tracks, current_track_id=9999)
    dialog.setAttribute(Qt.WA_DontShowOnScreen)
    dialog.show()
    try:
        app.processEvents()
        assert dialog.selected_track_id() == 9999
        assert dialog.list.verticalScrollBar().value() > 0
        dialog.search_edit.setText("演示歌手 00042")
        _wait(app, lambda: dialog.list.model().rowCount() == 1)
        assert not dialog.select_button.isEnabled()
        index = dialog.list.model().index(0)
        assert index.data(Qt.UserRole) == 42
        dialog.list.setCurrentIndex(index)
        assert dialog.selected_track_id() == 42
        dialog.list.doubleClicked.emit(index)
        assert dialog.result() == QDialog.Accepted
    finally:
        dialog.close()
        dialog.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_headphone_picker_loads_photo_and_clears_filtered_selection(tmp_path):
    app = _app()
    image = QImage(100, 100, QImage.Format_RGB32)
    image.fill(Qt.GlobalColor.blue)
    photo_path = tmp_path / "headphone.png"
    assert image.save(str(photo_path))
    curve_path = tmp_path / "curve.txt"
    curve_path.write_text("20 1\n1000 0\n20000 -4\n", encoding="ascii")
    headphones = [
        Headphone(1, "参考耳机", str(curve_path), 3, 20, 20000, "测量台",
                  photo=Photo(1, str(photo_path), "示例", 100, 100, False)),
        Headphone(2, "另一副耳机", str(tmp_path / "missing.txt"), 3, 20, 20000, "测量台"),
    ]
    dialog = HeadphonePickerDialog(None, headphones, title="目标耳机", current_id=1,
                                   allow_none=True, none_label="原声")
    dialog.setAttribute(Qt.WA_DontShowOnScreen)
    dialog.show()
    try:
        model = dialog.list.model()
        assert dialog.selected_headphone_id() == 1
        assert dialog.note_label.text() == ""
        _wait(app, lambda: model.index(1).data(Qt.DecorationRole) is not None)
        dialog.search_edit.setText("参考 测量台")
        assert dialog.selected_headphone_id() == 1
        dialog.search_edit.setText("另一副")
        assert not dialog.select_button.isEnabled()
        assert dialog.name_label.text() == "原声"
        dialog.list.setCurrentIndex(model.index(1))
        assert dialog.selected_headphone_id() == 2
        assert dialog.note_label.text().startswith("无法预览曲线")
        dialog.list.setCurrentIndex(model.index(0))
        assert dialog.select_button.isEnabled()
        assert dialog.selected_headphone_id() is None
    finally:
        dialog.close()
        dialog.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_picker_suspends_wallpaper_during_modal_dialog(tmp_path, monkeypatch):
    app = _app()
    window, repo, *_ = _window(tmp_path, app)
    window.wallpaper.configure(Appearance(mode="flow"))

    def run_picker(dialog):
        assert not window.wallpaper.clock.isActive()
        QTest.qWait(30)
        assert not window.wallpaper.clock.isActive()
        dialog.reject()
        return dialog.result()

    try:
        assert window.wallpaper.clock.isActive()
        monkeypatch.setattr(SongPickerDialog, "exec", run_picker)
        monkeypatch.setattr(HeadphonePickerDialog, "exec", run_picker)
        for open_picker in (window._on_album_clicked, window._open_source_picker, window._open_target_picker):
            open_picker()
            assert window.wallpaper.clock.isActive()
    finally:
        _close(app, window, repo)
