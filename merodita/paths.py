"""应用目录管理。"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import APP_FOLDER

# Names from the pre-2.11 SonnetCloudAudition releases that need a one-time import.
LEGACY_APP_FOLDER = "SonnetCloudAudition"
LEGACY_DB_NAME = "sonnet.db"


def package_asset(name: str) -> Path:
    if hasattr(sys, "_MEIPASS"):
        base = Path(getattr(sys, "_MEIPASS")) / "merodita" / "assets"
    else:
        base = Path(__file__).resolve().parent / "assets"
    return base / name


def _portable_base() -> Path:
    """旧版（v1）可移动数据目录所在的位置。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _project_root() -> Path | None:
    if getattr(sys, "frozen", False):
        start = Path(sys.executable).resolve().parent
    else:
        start = Path(__file__).resolve().parent.parent
    for candidate in (start, *start.parents):
        if (candidate / "Merodita.bat").exists() or (candidate / "merodita" / "app.py").exists():
            return candidate
    return None


def _project_base() -> Path:
    """找到一个不受打包更新影响的工程根目录。

    v1 把用户数据放在 dist/Merodita/data 里，重新打包时会被删掉。
    v2 默认使用工程根目录下的 data，并兼容直接双击 exe 启动。
    """
    if getattr(sys, "frozen", False):
        start = Path(sys.executable).resolve().parent
    else:
        start = Path(__file__).resolve().parent.parent
    return _project_root() or start


def stable_data_root() -> Path:
    return _project_base() / "data"


def _appdata_base() -> Path | None:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(base) if base else None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path.home() / ".local" / "share"


def _appdata_root() -> Path:
    base = _appdata_base()
    if base is not None:
        return base / APP_FOLDER
    return Path(tempfile.gettempdir()) / APP_FOLDER


def legacy_data_roots() -> list[Path]:
    """旧版本可能用过的用户数据位置，仅用于一次性迁移。"""
    base = _project_base()
    candidates = [
        _portable_base() / "data",
        base / "dist" / "Sonnet" / "data",
        base / "dist" / "Merodita" / "data",
        _appdata_root(),
    ]
    appdata_base = _appdata_base()
    if appdata_base is not None:
        candidates.append(appdata_base / LEGACY_APP_FOLDER)
    candidates.append(Path(tempfile.gettempdir()) / LEGACY_APP_FOLDER)
    candidates.append(Path(tempfile.gettempdir()) / APP_FOLDER)
    stable = stable_data_root()
    unique: list[Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved != stable and resolved not in unique:
            unique.append(resolved)
    return unique


def _is_writable_directory(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_probe_{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def candidate_data_roots() -> list[Path]:
    override = os.environ.get("MERODITA_HOME")
    if override:
        return [Path(override).expanduser().resolve()]

    if _project_root() is not None:
        # 在项目目录内运行时，优先使用项目根目录下不受打包更新影响的数据目录。
        candidates = [stable_data_root(), _portable_base() / "data", _appdata_root()]
    else:
        # 单独移动出去的程序包使用当前用户的 AppData，避免更新程序时丢失数据。
        candidates = [_appdata_root(), _portable_base() / "data", stable_data_root()]
    candidates.append(Path(tempfile.gettempdir()) / APP_FOLDER)

    unique: list[Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved not in unique:
            unique.append(resolved)
    return unique


def default_data_root() -> Path:
    candidates = candidate_data_roots()
    for candidate in candidates:
        if _is_writable_directory(candidate):
            return candidate
    # 所有位置都不可写时返回最后一个候选，后续 ensure 会给出明确错误。
    return candidates[-1]


def _copy_missing(source: Path, target: Path) -> None:
    """把旧数据合并进新目录，不覆盖新目录里已经存在的文件。"""
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            _copy_missing(child, target / child.name)
    elif source.is_file() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _rewrite_asset_paths(db_path: Path, old_root: Path, new_root: Path) -> None:
    """迁移后数据库里保存的还是旧绝对路径，需要一起改掉。"""
    old_prefix = os.path.normcase(str(old_root).rstrip("\\/")) + os.sep
    new_prefix = str(new_root).rstrip("\\/") + os.sep
    connection = sqlite3.connect(str(db_path))
    try:
        for table, column in (
            ("headphones", "curve_path"),
            ("photos", "path"),
            ("covers", "path"),
        ):
            rows = connection.execute(f"SELECT id, {column} FROM {table}").fetchall()
            for row_id, value in rows:
                if not value:
                    continue
                normalized = os.path.normcase(str(value))
                if normalized.startswith(old_prefix):
                    new_value = new_prefix + str(value)[len(old_prefix):]
                elif normalized == os.path.normcase(str(old_root)):
                    new_value = str(new_root)
                else:
                    continue
                connection.execute(
                    f"UPDATE {table} SET {column} = ? WHERE id = ?",
                    (new_value, row_id),
                )
        connection.commit()
    finally:
        connection.close()


def _copy_database(source_db: Path, target_db: Path) -> None:
    """Safely snapshot a live SQLite database, including an uncheckpointed WAL."""
    source = sqlite3.connect(f"file:{source_db.as_posix()}?mode=ro", uri=True)
    target = sqlite3.connect(str(target_db))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def _migrate_backup_files(target: Path, legacy: Path) -> None:
    """Rename Sonnet-era backup files and rewrite their stored asset paths."""
    backup_dir = target / "backups"
    if not backup_dir.is_dir():
        return
    for backup in sorted(backup_dir.iterdir()):
        if not backup.is_file():
            continue
        if backup.name.startswith("sonnet-"):
            renamed = backup.with_name("merodita-" + backup.name[len("sonnet-"):])
            if not renamed.exists():
                backup.rename(renamed)
                backup = renamed
        if backup.suffix.lower() == ".db":
            try:
                _rewrite_asset_paths(backup, legacy, target)
            except sqlite3.DatabaseError:
                continue


def migrate_legacy_data(paths: "AppPaths") -> Path | None:
    """Import Sonnet-era data once, including assets, settings and backups."""
    target = paths.root
    target_db = paths.db_path
    if target_db.exists():
        return None
    target.mkdir(parents=True, exist_ok=True)

    # A source checkout can contain the old database next to the new filename.
    local_legacy_db = target / LEGACY_DB_NAME
    if local_legacy_db.is_file():
        _copy_database(local_legacy_db, target_db)
        _migrate_backup_files(target, target)
        return target

    for legacy in legacy_data_roots():
        source_db = None
        for name in ("merodita.db", LEGACY_DB_NAME):
            candidate = legacy / name
            if candidate.is_file():
                source_db = candidate
                break
        if source_db is None:
            continue
        for child in legacy.iterdir():
            if child.name in {
                "cache",
                "logs",
                "sonnet.db",
                "sonnet.db-wal",
                "sonnet.db-shm",
                "merodita.db",
                "merodita.db-wal",
                "merodita.db-shm",
            }:
                continue
            _copy_missing(child, target / child.name)
        _copy_database(source_db, target_db)
        _rewrite_asset_paths(target_db, legacy, target)
        _migrate_backup_files(target, legacy)
        return legacy
    return None


class AppPaths:
    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).expanduser().resolve() if root else default_data_root()
        self.db_path = self.root / "merodita.db"
        self.settings_path = self.root / "settings.ini"
        self.device_state_path = self.root / "device_chain.json"
        self.curves_dir = self.root / "curves"
        self.photos_dir = self.root / "photos"
        self.covers_dir = self.root / "covers"
        self.cache_dir = self.root / "cache"
        self.renders_dir = self.cache_dir / "renders"
        self.exports_dir = self.root / "exports"
        self.log_dir = self.root / "logs"
        self.backups_dir = self.root / "backups"
        self.autoeq_dir = self.root / "autoeq"
        # 4.6.0 Ambitus: applied environment mix and imported recordings live
        # beside, never inside, the music library and render cache.
        self.ambient_config_path = self.root / "ambient.json"
        self.ambient_dir = self.root / "ambient"
        self.ambient_imports_dir = self.ambient_dir / "imports"

    def ensure(self) -> None:
        for path in (
            self.root,
            self.curves_dir,
            self.photos_dir,
            self.covers_dir,
            self.cache_dir,
            self.renders_dir,
            self.log_dir,
            self.backups_dir,
            self.autoeq_dir,
            self.autoeq_dir / "curves",
            self.ambient_dir,
            self.ambient_imports_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
