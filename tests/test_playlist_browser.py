import pytest
from PySide6.QtWidgets import QApplication, QDialog, QWidget
from PySide6.QtCore import Qt

from merodita.db import Repository
from merodita.ui import playlist_browser as browser


@pytest.fixture
def sample(tmp_path):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    repo = parent.repository = Repository(tmp_path / 'songs.db')
    songs = [repo.add_track(tmp_path / f'{title}.wav', title, '海风', '夏天', 65000, 44100, 2, 'wav')
             for title in ['North', 'South', 'Clouds']]
    repo.set_track_favorite(songs[1].id, True)
    playlist = repo.create_playlist('行旅')
    repo.add_tracks_to_playlist(playlist.id, [songs[2].id, songs[0].id])
    parent._playlist_id = playlist.id
    dialog = browser.PlaylistBrowser(parent)
    dialog.setAttribute(Qt.WA_DontShowOnScreen)
    dialog.show()
    app.processEvents()
    yield dialog, repo, songs, playlist.id
    dialog.close()
    parent.deleteLater()
    app.processEvents()
    repo.close()


def test_search_and_play(sample):
    dialog, repo, songs, key = sample
    assert dialog.playlist_id == key
    assert '02:10' in dialog.songs.summary.text()
    dialog.songs.search.setText('NORTH 夏天')
    assert dialog._ids() == [songs[0].id]
    dialog.play.click()
    assert dialog.action == 'play' and dialog.track_ids == [songs[0].id]
    assert not dialog.changed


def test_special_lists_and_actions(sample):
    dialog, repo, songs, key = sample
    dialog.lists.setCurrentRow(0)
    assert dialog.playlist_id is None and len(dialog._ids()) == 3
    dialog.lists.setCurrentRow(1)
    assert dialog.playlist_id == -1 and dialog._ids() == [songs[1].id]
    assert not any(b.isEnabled() for b in [dialog.delete, dialog.remove, dialog.rename, dialog.add])
    dialog._finish('browse', [])
    assert dialog.action == 'browse' and not dialog.track_ids and not dialog.changed


def test_modify_playlist_preserves_library(sample, monkeypatch):
    dialog, repo, songs, key = sample
    monkeypatch.setattr(browser, 'ask_text', lambda *args: ('夜航', True))
    dialog.rename.click()
    assert dialog.changed and repo.get_playlist(key).name == '夜航'
    def add_all(picker):
        picker.songs.table.selectAll()
        return QDialog.Accepted
    monkeypatch.setattr(browser._Picker, 'exec', add_all)
    dialog.add.click()
    assert dialog._ids() == [songs[2].id, songs[0].id, songs[1].id]
    dialog.songs.table.selectAll()
    monkeypatch.setattr(browser.AppMessageBox, 'question', lambda *args: browser.AppMessageBox.No)
    dialog.remove.click()
    assert len(repo.playlist_track_ids(key)) == 3
    monkeypatch.setattr(browser.AppMessageBox, 'question', lambda *args: browser.AppMessageBox.Yes)
    dialog.remove.click()
    assert not repo.playlist_track_ids(key)
    dialog.delete.click()
    assert repo.get_playlist(key) is None and len(repo.list_tracks()) == 3
    dialog._create()
    assert repo.get_playlist(dialog.playlist_id).name == '夜航'
    dialog.reject()
    assert dialog.changed and dialog.action == ''


def test_append_selection(sample):
    dialog, repo, songs, key = sample
    dialog.songs.table.selectRow(1)
    dialog.append.click()
    assert dialog.action == 'append' and dialog.track_ids == [songs[0].id]
    assert not dialog.changed
