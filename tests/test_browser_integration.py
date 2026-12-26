from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from merodita.db import Repository
from merodita.folders import FolderStore
from merodita.library import LibraryService
from merodita.paths import AppPaths
from merodita.ui.folder_sync import FolderSync, SyncDialog
from merodita.ui import main_window as ui
from merodita.ui.theme import COLORS, load_ui_style, load_ui_theme


def test_folder_sync_keeps_library_and_playlist(tmp_path):
    app = QApplication.instance() or QApplication([])
    paths = AppPaths(tmp_path / 'profile')
    paths.ensure()
    folder = tmp_path / '音乐'
    folder.mkdir()
    store = FolderStore(paths)
    root = store.add(folder)
    song = folder / 'song.flac'
    sf.write(song, np.zeros(44100), 44100)
    repo = Repository(paths.db_path)
    try:
        def sync():
            job = FolderSync(paths, store, root)
            SyncDialog(None, job).run()
            assert not job.isRunning()
            return job

        assert sync().added == 1
        track = repo.list_tracks()[0]
        playlist = repo.create_playlist('保留')
        repo.add_tracks_to_playlist(playlist.id, [track.id])
        repo.set_track_favorite(track.id, True)
        assert sync().added == 0
        folder.rename(tmp_path / '离线')
        assert sync().failure and store.tracks(root, repo.list_tracks())
        (tmp_path / '离线').rename(folder)
        song.rename(tmp_path / 'moved.flac')
        assert sync().total == 0 and not store.tracks(root, repo.list_tracks())
        assert repo.get_track(track.id).favorite and repo.playlist_track_ids(playlist.id) == [track.id]
        (tmp_path / 'moved.flac').rename(song)
        assert sync().added == 0 and len(store.tracks(root, repo.list_tracks())) == 1
    finally:
        repo.close()
        app.processEvents()


def test_main_window_browse_and_switch_style(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    paths = AppPaths(tmp_path / 'profile')
    paths.ensure()
    repo = Repository(paths.db_path)
    win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.show()
    try:
        root = win._folders.add(tmp_path / 'music')
        sub = Path(root) / 'rain'
        a, b = [repo.add_track(p, p.stem, '夏', '海', 1234, 44100, 2, 'flac')
                for p in (sub / 'sky.flac', tmp_path / 'other.flac')]
        win._all_tracks = repo.list_tracks()
        win._queue_ids = [b.id, b.id]
        win._save_queue_state()
        def folders(d):
            assert d.select_folder(root, str(sub))
            d._finish('browse')
            return QDialog.Accepted
        monkeypatch.setattr(ui.FolderBrowser, 'exec', folders)
        win._browse_folders()
        assert [t.id for t in win._tracks] == [a.id]
        assert win._queue_ids == [b.id, b.id]
        win._browser_playback('append', [a.id])
        assert win._queue_ids == [b.id, b.id, a.id]
        def playlists(d):
            d.lists.setCurrentRow(0)
            d._finish('browse', [])
            return QDialog.Accepted
        monkeypatch.setattr(ui.PlaylistBrowser, 'exec', playlists)
        win._browse_playlists()
        assert not win._folder_root and len(win._tracks) == 2
        assert win._queue_ids == [b.id, b.id, a.id]
        for style in ('classic', 'modern'):
            def choose(d):
                d.style_combo.setCurrentIndex(d.style_combo.findData(style))
                d.theme_combo.setCurrentIndex(d.theme_combo.findData('blue'))
                return QDialog.Accepted
            monkeypatch.setattr(ui.SettingsDialog, 'exec', choose)
            win._open_settings()
            app.processEvents()
            assert load_ui_style(paths.settings_path) == style
            assert load_ui_theme(paths.settings_path) == 'blue'
            assert bool(COLORS.get('mist')) == (style == 'modern')
            assert win._footer_controls.indexOf(win.time_label) == (0 if style == 'modern' else 3)
    finally:
        win.close()
        app.processEvents()
        repo.close()
