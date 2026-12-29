"""Render real-Qt Ambitus screenshots into an isolated temporary profile.

The page is not a mock-up: every image is a QWidget.grab() of the shipping
MainWindow.  Playback calls are stubbed only to avoid opening the developer's
audio hardware while capturing visual states.
"""

from __future__ import annotations

import gc
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.paths import AppPaths
from merodita.ui import main_window as ui
from merodita.ui.theme import apply_ui_theme


def capture(app, out: Path, *, theme: str, style: str, font_size: int, size: tuple[int, int], setup) -> None:
    apply_ui_theme(app, "Microsoft YaHei UI", font_size, theme, style)
    with tempfile.TemporaryDirectory(prefix="merodita-ambient-capture-") as folder:
        paths = AppPaths(Path(folder) / "profile")
        paths.ensure()
        repo = Repository(paths.db_path)
        win = ui.MainWindow(paths, repo, LibraryService(repo, paths))
        win.player.set_ambient = lambda *args, **kwargs: None  # visual capture only
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.resize(*size)
        win.show()
        app.processEvents()
        win.top_plugins_button.click()
        win.plugin_workspace.select_plugin(3)
        app.processEvents()
        page = win.plugin_workspace.environment_page
        setup(page)
        app.processEvents()
        app.processEvents()
        pixmap = win.grab()
        out.parent.mkdir(parents=True, exist_ok=True)
        if not pixmap.save(str(out)):
            raise RuntimeError(f"could not save {out}")
        print(f"{out}: {pixmap.width()}x{pixmap.height()} theme={theme}/{style} font={font_size} request={page.card_status()}")
        win._shutdown_resources()
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        repo.close()
        gc.collect()
        app.processEvents()


def main() -> int:
    app = QApplication([])
    app.setStyle("Fusion")
    out = ROOT / "docs" / "screenshots"
    capture(app, out / "ambient-light.png", theme="mist_blue", style="modern", font_size=13,
            size=(1440, 900), setup=lambda page: None)

    def edited_preview(page):
        page._load_builtin_mix("amb_601")  # 夜行列车
        page.master_spin.setValue(25)
        page._layer_cards[page._draft.layers[1].uid].level_spin.setValue(26)
        page.enable_button.setChecked(True)
        page.follow_combo.setCurrentIndex(page.follow_combo.findData(False))
        page.start_preview()

    capture(app, out / "ambient-dark.png", theme="mist_navy", style="modern", font_size=13,
            size=(1440, 900), setup=edited_preview)
    capture(app, out / "ambient-rose-large-font.png", theme="mist_rose", style="modern", font_size=16,
            size=(1320, 800), setup=lambda page: page._load_builtin_mix("amb_403"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
