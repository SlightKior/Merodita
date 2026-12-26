"""音乐目录索引。只保存目录与隐藏项，不移动文件，也不改变曲库。"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import wraps
from pathlib import Path

from .models import Track
from .paths import AppPaths


PathLike = str | Path


def _absolute(path: PathLike, base: str | None = None) -> str:
    value = os.fspath(path)
    if not value or "\0" in value:
        raise ValueError("目录或歌曲路径不能为空或包含空字符")
    # 不 resolve/stat：离线磁盘上的歌曲仍然能够归类。
    return os.path.abspath(os.path.join(base, value) if base else value)


def path_key(path: PathLike) -> str:
    """与 Windows 的大小写规则一致，统一绝对路径及分隔符。"""
    return os.path.normcase(_absolute(path)).casefold()


def is_audio_path(path: PathLike) -> bool:
    return os.path.splitext(path)[1].lower() in {".mp3", ".flac"}


def _prefix(key: str) -> str:
    return key if key.endswith(os.sep) else key + os.sep


@dataclass(frozen=True)
class _Folder:
    path: str
    excluded: dict[str, str] = field(default_factory=dict)
    # None 表示尚未完成扫描，空集合则表示已扫描且无歌曲。
    available: frozenset[str] | None = None


def _serialized(method):
    """后台更新与主线程编辑串行提交；扫描和只读列表不占用写锁。"""
    @wraps(method)
    def commit(self, *args, **kwargs):
        with self._write_lock:
            return method(self, *args, **kwargs)

    return commit


class FolderStore:
    """每个注册目录独立维护隐藏项；只在用户修改时原子替换配置。"""

    def __init__(self, paths: AppPaths) -> None:
        self.path = paths.root / "folders.json"
        self._write_lock = threading.Lock()
        self._folders: dict[str, _Folder] = {}
        self.load_error: str | None = None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if data["version"] != 1 or not isinstance(data["roots"], list):
                raise ValueError("无法识别目录配置版本")
            for item in data["roots"]:
                root = item["path"]
                hidden = item["excluded"]
                if not os.path.isabs(root) or not isinstance(hidden, list):
                    raise ValueError("目录配置格式错误")
                key = path_key(root)
                entries = {}
                for path in hidden:
                    if not os.path.isabs(path) or not path_key(path).startswith(_prefix(key)):
                        raise ValueError("隐藏项不属于对应目录")
                    entries.setdefault(path_key(path), _absolute(path))
                available = item.get("available")
                if available is not None:
                    if not isinstance(available, list) or not all(
                        os.path.isabs(p) and path_key(p).startswith(_prefix(key)) for p in available
                    ):
                        raise ValueError("目录快照格式错误")
                    available = frozenset(map(path_key, available))
                self._folders.setdefault(key, _Folder(_absolute(root), entries, available))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            self._folders.clear()
            self.load_error = f"无法读取目录配置，已保留原文件：{exc}"
            logging.getLogger(__name__).warning(self.load_error)

    def _save(self, folders: dict[str, _Folder]) -> None:
        if self.load_error:
            raise OSError(self.load_error)
        if folders == self._folders:
            return
        data = {
            "version": 1,
            "roots": [
                {
                    "path": entry.path,
                    "excluded": list(entry.excluded.values()),
                    "available": sorted(entry.available) if entry.available is not None else None,
                }
                for entry in folders.values()
            ],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, prefix="folders-", suffix=".tmp", delete=False
            ) as stream:
                tmp = Path(stream.name)
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        self._folders = folders

    def roots(self) -> list[str]:
        return [entry.path for entry in self._folders.values()]

    @_serialized
    def add(self, path: PathLike) -> str:
        root = _absolute(path)
        key = path_key(root)
        if key not in self._folders:
            self._save({**self._folders, key: _Folder(root)})
        return self._folders[key].path

    @_serialized
    def remove(self, path: PathLike) -> None:
        key = path_key(path)
        if key in self._folders:
            folders = self._folders.copy()
            del folders[key]
            self._save(folders)

    def excluded(self, root: PathLike) -> list[str]:
        entry = self._folders.get(path_key(root))
        return list(entry.excluded.values()) if entry else []

    @_serialized
    def record_scan(self, root: PathLike, paths: Iterable[PathLike]) -> None:
        """仅在成功的完整扫描后调用。过期任务不得恢复已取消注册的根。"""
        key = path_key(root)
        entry = self._folders.get(key)
        if entry is None:
            return
        prefix = _prefix(key)
        found = (path_key(_absolute(p, entry.path)) for p in paths)
        available = frozenset(k for k in found if k.startswith(prefix))
        self._save({**self._folders, key: replace(entry, available=available)})

    @_serialized
    def record_added(self, paths: Iterable[PathLike]) -> None:
        """把主窗口新导入的歌曲加入匹配的快照，不改变任何目录的隐藏项。"""
        folders = self._folders.copy()
        keys = set(map(path_key, paths))
        for key, entry in folders.items():
            if entry.available is not None:
                prefix = _prefix(key)
                added = {k for k in keys if k.startswith(prefix)}
                if added:
                    folders[key] = replace(entry, available=entry.available | added)
        self._save(folders)

    @_serialized
    def _set_hidden(self, root: PathLike, paths: Iterable[PathLike], hidden: bool) -> None:
        key = path_key(root)
        if key not in self._folders:
            raise ValueError("请先添加音乐目录")
        entry = self._folders[key]
        entries = entry.excluded.copy()
        restored = set()
        for item in paths:
            path = _absolute(item, entry.path)
            item_key = path_key(path)
            if not item_key.startswith(_prefix(key)):
                continue
            if hidden:
                entries.setdefault(item_key, path)
            else:
                entries.pop(item_key, None)
                restored.add(item_key)
        available = entry.available
        if restored and available is not None:
            available = available | restored
        self._save({**self._folders, key: replace(entry, excluded=entries, available=available)})

    def exclude(self, root: PathLike, paths: Iterable[PathLike]) -> None:
        self._set_hidden(root, paths, True)

    def include(self, root: PathLike, paths: Iterable[PathLike]) -> None:
        self._set_hidden(root, paths, False)

    def tracks(self, root: PathLike, tracks: Iterable[Track], subdir: PathLike | None = None) -> list[Track]:
        """保留曲库顺序，按上次成功扫描与隐藏状态过滤，不访问歌曲文件。"""
        key = path_key(root)
        entry = self._folders.get(key)
        if entry is None:
            return []
        prefix = _prefix(key)
        if subdir:
            child = _prefix(path_key(_absolute(subdir, _absolute(root))))
            if not child.startswith(prefix):
                return []
            prefix = child
        seen = set(entry.excluded)
        result = []
        for track in tracks:
            if not track.path:
                continue
            item_key = path_key(track.path)
            if entry.available is not None and item_key not in entry.available:
                continue
            if item_key.startswith(prefix) and item_key not in seen:
                seen.add(item_key)
                result.append(track)
        return result

    def scan(self, root: PathLike, cancel: Callable[[], bool] | None = None) -> list[str]:
        """递归扫描，不跟随子目录符号链接或联接；无法完整扫描时抛 OSError。"""
        key = path_key(root)
        entry = self._folders.get(key, _Folder(_absolute(root)))
        pending = [entry.path]
        result: dict[str, str] = {}

        def check_cancel() -> None:
            if cancel is not None and cancel():
                raise InterruptedError("目录扫描已取消")

        while pending:
            check_cancel()
            with os.scandir(pending.pop()) as children:
                for child in children:
                    check_cancel()
                    if child.is_dir(follow_symlinks=False):
                        if not child.is_junction():
                            pending.append(child.path)
                    elif is_audio_path(child.name) and child.is_file():
                        item_key = path_key(child.path)
                        if item_key not in entry.excluded:
                            result.setdefault(item_key, child.path)
        ordered = [result[k] for k in sorted(result)]
        check_cancel()
        return ordered
