"""应用目录管理。"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from . import APP_FOLDER


def package_asset(name: str) -> Path:
    if hasattr(sys, "_MEIPASS"):
        base = Path(getattr(sys, "_MEIPASS")) / "sonnet" / "assets"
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
        if (candidate / "Sonnet.bat").exists() or (candidate / "sonnet" / "app.py").exists():
            return candidate
    return None


def _project_base() -> Path:
    """找到一个不受打包更新影响的工程根目录。

    v1 把用户数据放在 dist/Sonnet/data 里，重新打包时会被删掉。
    v2 默认使用工程根目录下的 data，并兼容直接双击 exe 启动。
    """
    if getattr(sys, "frozen", False):
        start = Path(sys.executable).resolve().parent
    else:
        start = Path(__file__).resolve().parent.parent
    return _project_root() or start


def stable_data_root() -> Path:
    return _project_base() / "data"


def _appdata_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_FOLDER
    elif sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_FOLDER
    else:
        return Path.home() / ".local" / "share" / APP_FOLDER
    return Path(tempfile.gettempdir()) / APP_FOLDER


def legacy_data_roots() -> list[Path]:
    """旧版本可能用过的用户数据位置，仅用于一次性迁移。"""
    base = _project_base()
    candidates = [
        _portable_base() / "data",
        base / "dist" / "Sonnet" / "data",
        _appdata_root(),
        Path(tempfile.gettempdir()) / APP_FOLDER,
    ]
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
    override = os.environ.get("SONNET_HOME")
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


def migrate_legacy_data(paths: "AppPaths") -> Path | None:
    """首次启动 v2 时，把旧版数据目录完整迁移到稳定目录。"""
    target = paths.root
    if (target / "sonnet.db").exists():
        return None
    for legacy in legacy_data_roots():
        if not (legacy / "sonnet.db").exists():
            continue
        target.mkdir(parents=True, exist_ok=True)
        for child in legacy.iterdir():
            if child.name == "cache":
                continue
            _copy_missing(child, target / child.name)
        _rewrite_asset_paths(target / "sonnet.db", legacy, target)
        return legacy
    return None


class AppPaths:
    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).expanduser().resolve() if root else default_data_root()
        self.db_path = self.root / "sonnet.db"
        self.settings_path = self.root / "settings.ini"
        self.curves_dir = self.root / "curves"
        self.photos_dir = self.root / "photos"
        self.covers_dir = self.root / "covers"
        self.cache_dir = self.root / "cache"
        self.renders_dir = self.cache_dir / "renders"
        self.exports_dir = self.root / "exports"
        self.log_dir = self.root / "logs"
        self.backups_dir = self.root / "backups"
        self.autoeq_dir = self.root / "autoeq"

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
        ):
            path.mkdir(parents=True, exist_ok=True)
