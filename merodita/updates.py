"""Windows in-place update handoff and a pre-upgrade profile backup."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from PySide6.QtCore import QSettings

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{D7345056-EF85-4AE1-8D05-07C3E440EF86}_is1"


def installed_directory() -> Path | None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    import winreg

    try:
        executable = Path(sys.executable).resolve(strict=True)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            location, _ = winreg.QueryValueEx(key, "InstallLocation")
        directory = Path(location).resolve(strict=True)
        if executable == (directory / "Merodita.exe").resolve(strict=True):
            return directory
    except (OSError, TypeError):
        pass
    return None


def prepare_backup(paths, repository, settings: QSettings) -> Path:
    settings.sync()
    if settings.status() != QSettings.NoError:
        raise OSError("无法保存当前设置。")
    folder = Path(tempfile.mkdtemp(prefix=f"before-update-{date.today()}-", dir=paths.backups_dir))
    try:
        database = sqlite3.connect(folder / paths.db_path.name)
        try:
            repository.connection.backup(database)
        finally:
            database.close()
        if paths.settings_path.is_file():
            shutil.copy2(paths.settings_path, folder / paths.settings_path.name)
    except (OSError, sqlite3.Error):
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder


def start_installer(installer: Path, directory: Path) -> None:
    subprocess.Popen(
        [
            str(installer), f"/DIR={directory}", f"/MERODITAUPDATEPID={os.getpid()}",
            "/SILENT", "/NORESTART", "/NOCLOSEAPPLICATIONS",
        ],
        cwd=installer.parent,
        close_fds=True,
    )
