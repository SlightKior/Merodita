"""Shutdown must not kill a thread still executing a native DSP call."""
from threading import Event
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from merodita.render_controller import PrefetchController, RenderController


def test_shutdown_waits_for_render_and_cancels_prefetch():
    app = QApplication.instance() or QApplication([])
    for cls in (RenderController, PrefetchController):
        started, completed = Event(), Event()
        controller = cls()
        request = SimpleNamespace(job_id=7)

        def render(job):
            started.set()
            # Simulate a non-interruptible block longer than the old terminate timeout.
            Event().wait(1.1)
            completed.set()
            return job.job_id

        controller._worker.engine.render = render
        if isinstance(controller, PrefetchController):
            controller.start_batch([('next', request)])
        else:
            controller.request_render(request)
        try:
            assert started.wait(4)
        finally:
            controller.shutdown()
        assert completed.is_set()
        assert not controller._thread.isRunning()
        if isinstance(controller, PrefetchController):
            assert request.should_cancel()
        app.processEvents()
