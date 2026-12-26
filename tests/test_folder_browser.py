from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import QApplication, QFileDialog

from merodita.folders import FolderStore
from merodita.models import Track
from merodita.paths import AppPaths
from merodita.ui.app_dialogs import AppMessageBox
from merodita.ui.folder_browser import FolderBrowser


@pytest.fixture
def browser(tmp_path):
    app = QApplication.instance() or QApplication([])
    store = FolderStore(AppPaths(tmp_path / "data"))
    root = tmp_path / "music"
    store.add(root)
    tracks = []
    for i, name in enumerate(["a.flac", "live/b.mp3", "live/2024/c.flac", "lively/d.mp3"], 1):
        file = root / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(b"sample")
        tracks.append(Track(i, str(file), file.stem, artist="Artist " + str(i)))
    dialog = FolderBrowser(None, store, tracks)
    dialog.setAttribute(Qt.WA_DontShowOnScreen)
    dialog.show()
    app.processEvents()
    yield dialog
    dialog.close()
    dialog.deleteLater()
    app.processEvents()


def test_subdirectory_multiselect_and_append(browser):
    assert browser.model.rowCount() == 4
    sub = str(Path(browser.root) / "live")
    assert browser.select_folder(browser.root, sub)
    assert browser.subdir == sub
    assert browser.model.rowCount() == 2
    assert not browser.remove_button.isEnabled()
    for pos in (1, 0):
        browser.table.selectionModel().select(browser.model.index(pos, 0),
            QItemSelectionModel.Select | QItemSelectionModel.Rows)
    browser.append_button.click()
    assert browser.action == "append"
    assert browser.track_ids == [2, 3]


def test_search_and_play(browser):
    browser.search.setText("ARTIST 3")
    browser.search.returnPressed.emit()
    assert browser.model.rowCount() == 1
    browser.play_button.click()
    assert browser.action == "play" and browser.track_ids == [3]


def test_hide_restore_and_remove_no_deletions(browser, monkeypatch):
    root = browser.root
    song = Path(root) / "a.flac"
    browser.table.selectRow(0)
    browser.visibility_button.click()
    assert browser.model.rowCount() == 3
    assert browser.store.excluded(root) == [str(song)]
    browser.hidden_mode.setChecked(True)
    assert browser.model.rowCount() == 1
    assert not browser.play_button.isEnabled()
    browser.table.selectRow(0)
    browser.visibility_button.click()
    browser.hidden_mode.setChecked(False)
    assert browser.model.rowCount() == 4
    assert browser.store.excluded(root) == []
    monkeypatch.setattr(AppMessageBox, "question", lambda *args: AppMessageBox.Yes)
    browser.remove_button.click()
    assert browser.store.roots() == []
    assert browser.root == browser.subdir == browser.action == ""
    assert song.read_bytes() == b"sample"


def test_import_only_inside_root(browser, tmp_path, monkeypatch):
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"test")
    inside = str(Path(browser.root) / "a.flac")
    browser.store.exclude(browser.root, [inside])
    names = [str(outside), inside]
    errors = []
    monkeypatch.setattr(AppMessageBox, "warning", lambda *args: errors.append(args))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: (names, ""))
    browser.import_button.click()
    assert errors and browser.files == [] and not browser.action
    assert browser.store.excluded(browser.root) == [inside]
    names.remove(str(outside))
    browser.import_button.click()
    assert browser.files == [inside] and browser.action == "import"
    assert not browser.store.excluded(browser.root)


def test_scan_root_from_child(browser):
    root = browser.root
    sub = str(Path(root) / "live")
    browser.select_folder(root, sub)
    browser.scan_button.click()
    assert (browser.action, browser.root, browser.subdir) == ("scan", root, sub)
