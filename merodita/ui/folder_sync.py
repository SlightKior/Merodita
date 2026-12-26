"""Import folder tracks without blocking playback or sharing the UI SQLite connection."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout

from ..db import Repository
from ..folders import FolderStore, path_key
from ..library import LibraryService
from ..paths import AppPaths


class FolderSync(QThread):
    progress = Signal(int, int, str)

    def __init__(self, paths: AppPaths, store: FolderStore, root: str,
                 files: list[str] | None = None) -> None:
        super().__init__()
        self.paths, self.store, self.root, self.files = paths, store, root, files
        self.added = self.failed = self.total = 0
        self.errors: list[str] = []
        self.failure = ""
        self.cancelled = False

    def run(self) -> None:
        repository = None
        try:
            paths = self.files
            if paths is None:
                paths = self.store.scan(self.root, cancel=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                raise InterruptedError()
            repository = Repository(self.paths.db_path)
            library = LibraryService(repository, self.paths)
            known = {path_key(t.path) for t in repository.list_tracks()}
            self.total = len(paths)
            imported = []
            for i, path in enumerate(paths, 1):
                if self.isInterruptionRequested():
                    raise InterruptedError()
                if i == 1 or i % 16 == 0 or i == self.total:
                    self.progress.emit(i, self.total, Path(path).name)
                key = path_key(path)
                if key in known:
                    continue
                try:
                    library.import_track(path)
                except Exception as exc:
                    self.failed += 1
                    if len(self.errors) < 6:
                        self.errors.append(f"{Path(path).name}：{exc}")
                else:
                    known.add(key)
                    imported.append(path)
                    self.added += 1
            if self.isInterruptionRequested():
                raise InterruptedError()
            if self.files is None:
                self.store.record_scan(self.root, paths)
            else:
                self.store.include(self.root, paths)
            if imported:
                self.store.record_added(imported)
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.failure = str(exc) or type(exc).__name__
        finally:
            if repository is not None:
                repository.close()

    def summary(self) -> str:
        if self.failure:
            return f"更新失败：{self.failure}\n已入库的歌曲不会被删除。"
        if self.cancelled:
            return f"已停止，保留本次已导入的 {self.added} 首歌曲。"
        return f"共发现 {self.total} 首，新增 {self.added} 首，失败 {self.failed} 首。"


class SyncDialog(QDialog):
    def __init__(self, parent, job: FolderSync) -> None:
        super().__init__(parent)
        self.job = job
        self.setWindowTitle("更新文件夹")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(16)
        self.label = QLabel("正在扫描文件夹及子目录…")
        self.label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)
        self.stop = QPushButton("停止更新")
        self.stop.clicked.connect(self.reject)
        layout.addWidget(self.stop, 0, Qt.AlignRight)
        job.progress.connect(self.show_progress)
        job.finished.connect(self.accept)

    def show_progress(self, index: int, count: int, name: str) -> None:
        if self.job.isInterruptionRequested():
            return
        self.bar.setRange(0, count)
        self.bar.setValue(index)
        self.label.setText(self.fontMetrics().elidedText(f"{index} / {count}   {name}", Qt.ElideMiddle, 365))

    def reject(self) -> None:
        if self.job.isRunning():
            self.job.requestInterruption()
            self.stop.setEnabled(False)
            self.label.setText("正在停止，已入库的歌曲会保留…")
        else:
            super().reject()

    def run(self) -> None:
        self.job.start()
        try:
            self.exec()
        finally:
            if self.job.isRunning():
                self.job.requestInterruption()
            self.job.wait()
            self.deleteLater()
