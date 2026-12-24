"""Qt 后台渲染线程。"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .rendering import RenderCancelled, RenderEngine, RenderRequest


class _RenderWorker(QObject):
    finished = Signal(int, object)
    failed = Signal(int, str)
    progress = Signal(int, str)

    def __init__(self) -> None:
        super().__init__()
        self.engine = RenderEngine()

    @Slot(object)
    def render(self, request: RenderRequest) -> None:
        try:
            request.progress = lambda message: self.progress.emit(request.job_id, message)
            result = self.engine.render(request)
            self.finished.emit(request.job_id, result)
        except RenderCancelled:
            # 更新后的请求已经排在队列里，这个旧任务直接放弃。
            return
        except Exception as exc:
            self.failed.emit(request.job_id, str(exc) or exc.__class__.__name__)


class RenderController(QObject):
    render_finished = Signal(int, object)
    render_failed = Signal(int, str)
    render_progress = Signal(int, str)
    _requested = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread = QThread()
        self._worker = _RenderWorker()
        self._worker.moveToThread(self._thread)
        self._requested.connect(self._worker.render)
        self._worker.finished.connect(self.render_finished.emit)
        self._worker.failed.connect(self.render_failed.emit)
        self._worker.progress.connect(self.render_progress.emit)
        self._thread.start()

    def request_render(self, request: RenderRequest) -> None:
        self._requested.emit(request)

    def shutdown(self) -> None:
        try:
            self._thread.quit()
            if not self._thread.wait(1000):
                # 关闭窗口时如果极长的渲染还没结束，避免留下仍在运行的 QThread。
                self._thread.requestInterruption()
                self._thread.terminate()
                self._thread.wait(500)
        except Exception:
            pass
