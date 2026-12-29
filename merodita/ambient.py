"""Environment-sound catalog, editable mixes and durable user data.

The audio renderer lives in :mod:`merodita.ambient_audio`.  This module is
deliberately free of Qt widgets so recipes and persistence can be tested on
their own.  Built-in recipes are immutable; user edits always live in a
separate draft until they are applied or saved.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Iterable
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

import numpy as np
import soundfile as sf

from .paths import package_asset

CONFIG_SCHEMA = 1
ARCHIVE_KIND = "merodita.ambient.mix"
ARCHIVE_VERSION = 1
MAX_LAYERS = 6
MAX_MASTER = 100
MAX_LEVEL = 100
MAX_INTERVAL_S = 600.0
MIN_INTERVAL_S = 1.0
MAX_MIX_NAME = 40
DEFAULT_PRESET_ID = "amb_101"
DEFAULT_MASTER = 18
DEFAULT_LEVEL = 30
TIMER_CHOICES = (0, 15, 30, 60, 90)
MAX_TIMER_MINUTES = 240
MAX_IMPORT_BYTES = 1024 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED = 1536 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 80
ALLOWED_RECORDING_SUFFIXES = (".wav", ".flac", ".ogg")
_HEX_ID = re.compile(r"^[a-zA-Z0-9_.:-]{1,80}$")


class AmbientError(ValueError):
    """A user-presentable ambient catalog or archive error."""


class AmbientNameConflict(AmbientError):
    def __init__(self, name: str, mix_id: str, *, readonly: bool = False) -> None:
        super().__init__(f"已经有名为“{name}”的搭配")
        self.name = name
        self.mix_id = mix_id
        self.readonly = readonly


def _finite_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def _bounded_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def atomic_write_json(path: Path | str, data: Any) -> None:
    """Replace a JSON file atomically, never leaving half a draft on disk."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class AmbientSource:
    id: str
    name: str
    kind: str
    builtin: bool = True
    procedural: bool = False
    interval_min_s: float = 0.0
    interval_max_s: float = 0.0
    variants: int = 1

    @property
    def is_event(self) -> bool:
        return self.kind in {"event", "random"}

    @property
    def kind_label(self) -> str:
        if self.procedural:
            return "程序噪声"
        return "随机事件" if self.is_event else "连续底声"


@dataclass(frozen=True)
class AmbientCategory:
    index: int
    name: str
    rect: tuple[int, int, int, int]


@dataclass
class AmbientLayer:
    source: str
    level: int = DEFAULT_LEVEL
    pan: int = 0  # -100 left … +100 right
    muted: bool = False
    solo: bool = False
    mode: str = ""  # empty = derive from source; imported recordings use loop/random
    interval_min_s: float | None = None
    interval_max_s: float | None = None
    uid: str = field(default_factory=lambda: "layer-" + uuid.uuid4().hex[:12])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.uid,
            "source": self.source,
            "level": int(self.level),
            "pan": int(self.pan),
            "muted": bool(self.muted),
            "solo": bool(self.solo),
            "mode": self.mode,
            "interval_min_s": self.interval_min_s,
            "interval_max_s": self.interval_max_s,
        }

    @classmethod
    def from_dict(cls, value: Any, sources: dict[str, AmbientSource]) -> "AmbientLayer":
        if not isinstance(value, dict):
            raise AmbientError("声层数据格式错误")
        source_id = str(value.get("source", ""))
        if source_id not in sources:
            raise AmbientError(f"未知声源：{source_id or '（空）'}")
        source = sources[source_id]
        mode = str(value.get("mode", "") or "")
        if not source.builtin:
            mode = mode if mode in {"loop", "random"} else "loop"
        else:
            mode = ""
        minimum = value.get("interval_min_s")
        maximum = value.get("interval_max_s")
        if (mode == "random" or source.is_event) and not source.builtin:
            low = _finite_float(minimum, MIN_INTERVAL_S, MAX_INTERVAL_S, 18.0)
            high = _finite_float(maximum, low, MAX_INTERVAL_S, max(low, 45.0))
        else:
            low = None if minimum is None else _finite_float(minimum, MIN_INTERVAL_S, MAX_INTERVAL_S, MIN_INTERVAL_S)
            high = None if maximum is None else _finite_float(maximum, MIN_INTERVAL_S, MAX_INTERVAL_S, MAX_INTERVAL_S)
        uid = str(value.get("id") or "")
        if not _HEX_ID.match(uid) or not uid.startswith("layer-"):
            uid = "layer-" + uuid.uuid4().hex[:12]
        return cls(
            source=source_id,
            level=_bounded_int(value.get("level"), 0, MAX_LEVEL, DEFAULT_LEVEL),
            pan=_bounded_int(value.get("pan"), -100, 100, 0),
            muted=bool(value.get("muted", False)),
            solo=bool(value.get("solo", False)),
            mode=mode,
            interval_min_s=low,
            interval_max_s=high,
            uid=uid,
        )

    def clone(self, *, fresh_uid: bool = False) -> "AmbientLayer":
        result = copy.deepcopy(self)
        if fresh_uid:
            result.uid = "layer-" + uuid.uuid4().hex[:12]
        return result


@dataclass
class AmbientMix:
    id: str
    name: str
    art: int
    master: int = DEFAULT_MASTER
    layers: list[AmbientLayer] = field(default_factory=list)
    builtin: bool = False

    def clone(self, *, fresh_uids: bool = False, user: bool = False) -> "AmbientMix":
        result = copy.deepcopy(self)
        if fresh_uids:
            for layer in result.layers:
                layer.uid = "layer-" + uuid.uuid4().hex[:12]
        if user:
            result.id = "mix-" + uuid.uuid4().hex[:12]
            result.builtin = False
        return result

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "art": int(self.art),
            "master": int(self.master),
            "builtin": bool(self.builtin),
            "layers": [layer.to_dict() for layer in self.layers],
        }

    @classmethod
    def from_dict(
        cls, value: Any, sources: dict[str, AmbientSource], categories: list[AmbientCategory]
    ) -> "AmbientMix":
        if not isinstance(value, dict):
            raise AmbientError("搭配数据格式错误")
        mix_id = str(value.get("id", ""))
        if not _HEX_ID.match(mix_id):
            raise AmbientError("搭配 ID 无效")
        name = str(value.get("name", "") or "").strip()[:MAX_MIX_NAME]
        if not name:
            raise AmbientError("搭配名称不能为空")
        art = _bounded_int(value.get("art"), 0, max(0, len(categories) - 1), 0)
        layers_value = value.get("layers", [])
        if not isinstance(layers_value, list) or len(layers_value) > MAX_LAYERS:
            raise AmbientError(f"每个搭配最多允许 {MAX_LAYERS} 个声层")
        layers = [AmbientLayer.from_dict(item, sources) for item in layers_value]
        return cls(
            id=mix_id,
            name=name,
            art=art,
            master=_bounded_int(value.get("master"), 0, MAX_MASTER, DEFAULT_MASTER),
            layers=layers,
            builtin=bool(value.get("builtin", False)),
        )

    def normalized_copy(self, sources: dict[str, AmbientSource]) -> "AmbientMix":
        """Clamp a draft in place-independent form before applying/saving."""

        result = self.clone()
        result.name = (result.name or "未命名搭配").strip()[:MAX_MIX_NAME]
        result.master = max(0, min(MAX_MASTER, int(result.master)))
        for layer in result.layers:
            layer.level = max(0, min(MAX_LEVEL, int(layer.level)))
            layer.pan = max(-100, min(100, int(layer.pan)))
            source = sources.get(layer.source)
            if source is not None and not source.builtin:
                layer.mode = layer.mode if layer.mode in {"loop", "random"} else "loop"
                if layer.mode == "random":
                    low = _finite_float(layer.interval_min_s, MIN_INTERVAL_S, MAX_INTERVAL_S, 18.0)
                    high = _finite_float(layer.interval_max_s, low, MAX_INTERVAL_S, max(low, 45.0))
                    layer.interval_min_s, layer.interval_max_s = low, high
                else:
                    layer.interval_min_s = layer.interval_max_s = None
            elif source is not None and source.is_event:
                # Built-in event types stay random; their per-mix timing is
                # adjustable and persisted, defaulting to the catalog range.
                low_default = source.interval_min_s or 9.0
                high_default = source.interval_max_s or max(low_default, 35.0)
                low = _finite_float(layer.interval_min_s, MIN_INTERVAL_S, MAX_INTERVAL_S, low_default)
                high = _finite_float(layer.interval_max_s, low, MAX_INTERVAL_S, max(low, high_default))
                layer.mode = ""
                layer.interval_min_s, layer.interval_max_s = low, high
            else:
                layer.mode = ""
                layer.interval_min_s = layer.interval_max_s = None
        result.layers = result.layers[:MAX_LAYERS]
        return result


@dataclass(frozen=True)
class AmbientCatalog:
    sources: tuple[AmbientSource, ...]
    categories: tuple[AmbientCategory, ...]
    presets: tuple[AmbientMix, ...]

    @property
    def source_map(self) -> dict[str, AmbientSource]:
        return {source.id: source for source in self.sources}

    @property
    def preset_map(self) -> dict[str, AmbientMix]:
        return {preset.id: preset for preset in self.presets}


@lru_cache(maxsize=1)
def load_catalog() -> AmbientCatalog:
    path = package_asset("ambient/catalog.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AmbientError("环境声素材目录损坏，请重新安装") from exc
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise AmbientError("不支持的环境声目录版本")
    sources = []
    for raw in data.get("sources", []):
        sources.append(
            AmbientSource(
                id=str(raw["id"]),
                name=str(raw["name"]),
                kind=str(raw["kind"]),
                builtin=True,
                procedural=bool(raw.get("procedural", False)),
                interval_min_s=float(raw.get("interval_min_s", 0.0) or 0.0),
                interval_max_s=float(raw.get("interval_max_s", 0.0) or 0.0),
                variants=int(raw.get("variants", 1) or 1),
            )
        )
    source_map = {source.id: source for source in sources}
    categories = tuple(
        AmbientCategory(
            index=index,
            name=str(raw["name"]),
            rect=tuple(int(item) for item in raw["rect"]),
        )
        for index, raw in enumerate(data.get("categories", []))
    )
    presets = []
    for raw in data.get("presets", []):
        preset = AmbientMix.from_dict({**raw, "builtin": True}, source_map, list(categories))
        presets.append(preset)
    if len(sources) != 31 or len(categories) != 9 or len(presets) != 36:
        raise AmbientError("环境声目录不完整")
    return AmbientCatalog(tuple(sources), categories, tuple(presets))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _validate_recording(path: Path) -> dict[str, Any]:
    """Read a recording to EOF in bounded blocks using the existing decoder."""

    try:
        info = sf.info(str(path))
        if info.frames <= 0 or not (8000 <= info.samplerate <= 192000) or info.channels not in (1, 2):
            raise AmbientError("录音必须是 8–192 kHz 的单声道或双声道音频")
        if info.frames / float(info.samplerate) > 2 * 60 * 60:
            raise AmbientError("录音超过 2 小时，无法导入")
        peak = 0.0
        with sf.SoundFile(str(path)) as stream:
            # Decode from beginning to end, including the final frame.  This
            # catches truncated/corrupt streams that a header-only check misses.
            while True:
                block = stream.read(65536, dtype="float32", always_2d=True)
                if len(block) == 0:
                    break
                if not np.isfinite(block).all():
                    raise AmbientError("录音包含无法解码的采样")
                peak = max(peak, float(np.max(np.abs(block))))
    except AmbientError:
        raise
    except Exception as exc:  # soundfile raises several backend-specific errors
        raise AmbientError("无法解码这个录音，请选择有效的 WAV、FLAC 或 OGG 文件") from exc
    return {
        "sample_rate": int(info.samplerate),
        "channels": int(info.channels),
        "frames": int(info.frames),
        "duration_s": round(info.frames / float(info.samplerate), 3),
        "peak": round(peak, 6),
    }


class AmbientStore:
    """Owns applied settings, saved mixes, favorites and imported recordings."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.directory = self.root / "ambient"
        self.config_path = self.root / "ambient.json"
        self.imports_path = self.directory / "imports.json"
        self.imports_dir = self.directory / "imports"
        self.catalog = load_catalog()
        self.builtin_sources = self.catalog.source_map
        self.builtin_mixes = self.catalog.preset_map
        self.imports: dict[str, dict[str, Any]] = {}
        self.user_mixes: dict[str, AmbientMix] = {}
        self.favorites: set[str] = set()
        self.enabled = False
        self.follow_music = True
        self.timer_minutes = 0
        self.effective = self.builtin_mixes[DEFAULT_PRESET_ID].clone()
        self._load_imports()
        self._load_config()

    # ------------------------------------------------------------------ state
    @property
    def sources(self) -> dict[str, AmbientSource]:
        result = dict(self.builtin_sources)
        for source_id, raw in self.imports.items():
            result[source_id] = AmbientSource(
                id=source_id,
                name=str(raw.get("name") or "我的录音"),
                kind=str(raw.get("kind") or "loop"),
                builtin=False,
                interval_min_s=float(raw.get("interval_min_s", 18.0) or 18.0),
                interval_max_s=float(raw.get("interval_max_s", 45.0) or 45.0),
            )
        return result

    def get_mix(self, mix_id: str) -> AmbientMix | None:
        if mix_id in self.builtin_mixes:
            return self.builtin_mixes[mix_id]
        return self.user_mixes.get(mix_id)

    def all_mixes(self) -> list[AmbientMix]:
        return [*self.catalog.presets, *self.user_mixes.values()]

    def _load_imports(self) -> None:
        if not self.imports_path.exists():
            return
        try:
            raw = json.loads(self.imports_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("schema") != 1:
                return
            entries = raw.get("sources", {})
            for source_id, item in entries.items():
                if not isinstance(item, dict) or not self._safe_import_id(source_id):
                    continue
                relative = PurePosixPath(str(item.get("path", "")))
                if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                    continue
                if relative.parts[0] != "imports":
                    continue
                path = (self.directory / Path(*relative.parts)).resolve()
                if not path.is_relative_to(self.directory.resolve()):
                    continue
                self.imports[source_id] = {**item, "id": source_id, "path": relative.as_posix()}
        except (OSError, ValueError, TypeError):
            self.imports = {}

    @staticmethod
    def _safe_import_id(value: str) -> bool:
        return bool(re.match(r"^imp-[0-9a-f]{12}$", value))

    def _load_config(self) -> None:
        if not self.config_path.exists():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("schema") != CONFIG_SCHEMA:
                return
            sources = self.sources
            categories = list(self.catalog.categories)
            restored: dict[str, AmbientMix] = {}
            for item in raw.get("user_mixes", []):
                try:
                    mix = AmbientMix.from_dict({**item, "builtin": False}, sources, categories)
                    if mix.id.startswith("mix-"):
                        restored[mix.id] = mix.normalized_copy(sources)
                except (AmbientError, TypeError, ValueError):
                    continue
            self.user_mixes = restored
            self.favorites = {
                str(item)
                for item in raw.get("favorites", [])
                if str(item) in self.builtin_mixes or str(item) in restored
            }
            self.enabled = bool(raw.get("enabled", False))
            self.follow_music = bool(raw.get("follow_music", True))
            self.timer_minutes = _bounded_int(raw.get("timer_minutes"), 0, MAX_TIMER_MINUTES, 0)
            try:
                effective = AmbientMix.from_dict(raw.get("effective"), sources, categories)
                # Applied settings are a value, not a reference to a builtin.
                effective.id = "applied"
                effective.builtin = False
                self.effective = effective.normalized_copy(sources)
            except (AmbientError, TypeError, ValueError):
                self.enabled = False
        except (OSError, ValueError, TypeError):
            self.enabled = False

    def _config_dict(self) -> dict[str, Any]:
        return {
            "schema": CONFIG_SCHEMA,
            "enabled": bool(self.enabled),
            "follow_music": bool(self.follow_music),
            "timer_minutes": int(self.timer_minutes),
            "effective": self.effective.to_dict(),
            "favorites": sorted(self.favorites),
            "user_mixes": [mix.to_dict() for mix in self.user_mixes.values()],
        }

    def persist(self) -> None:
        atomic_write_json(self.config_path, self._config_dict())

    def _persist_imports(self) -> None:
        payload = {"schema": 1, "sources": self.imports}
        atomic_write_json(self.imports_path, payload)

    # -------------------------------------------------------------- mutations
    def apply(
        self,
        draft: AmbientMix,
        *,
        enabled: bool,
        follow_music: bool,
        timer_minutes: int,
    ) -> AmbientMix:
        clean = draft.normalized_copy(self.sources)
        clean.id = "applied"
        clean.builtin = False
        previous = self.effective, self.enabled, self.follow_music, self.timer_minutes
        self.effective = clean
        self.enabled = bool(enabled)
        self.follow_music = bool(follow_music)
        self.timer_minutes = _bounded_int(timer_minutes, 0, MAX_TIMER_MINUTES, 0)
        try:
            self.persist()
        except OSError as exc:
            self.effective, self.enabled, self.follow_music, self.timer_minutes = previous
            raise AmbientError("无法保存环境声设置，请检查数据目录的写入权限") from exc
        return clean.clone()

    def unique_name(self, wanted: str, *, exclude_id: str | None = None) -> str:
        base = (wanted or "我的搭配").strip()[:MAX_MIX_NAME] or "我的搭配"
        existing = {
            mix.name.casefold()
            for mix in [*self.catalog.presets, *self.user_mixes.values()]
            if mix.id != exclude_id
        }
        if base.casefold() not in existing:
            return base
        index = 2
        while True:
            suffix = f" {index}"
            candidate = base[: MAX_MIX_NAME - len(suffix)] + suffix
            if candidate.casefold() not in existing:
                return candidate
            index += 1

    def save_user_mix(
        self, draft: AmbientMix, name: str, *, overwrite_id: str | None = None
    ) -> AmbientMix:
        clean_name = (name or "").strip()[:MAX_MIX_NAME]
        if not clean_name:
            raise AmbientError("请填写搭配名称")
        for preset in self.catalog.presets:
            if preset.name.casefold() == clean_name.casefold():
                raise AmbientNameConflict(clean_name, preset.id, readonly=True)
        for mix in self.user_mixes.values():
            if mix.name.casefold() == clean_name.casefold() and mix.id != overwrite_id:
                raise AmbientNameConflict(clean_name, mix.id)
        clean = draft.normalized_copy(self.sources)
        clean.name = clean_name
        clean.builtin = False
        if overwrite_id:
            if overwrite_id not in self.user_mixes:
                raise AmbientError("要覆盖的搭配已经不存在")
            clean.id = overwrite_id
        else:
            clean.id = "mix-" + uuid.uuid4().hex[:12]
        self.user_mixes[clean.id] = clean
        self.persist()
        return clean.clone()

    def update_user_mix(self, mix_id: str, **changes: Any) -> AmbientMix:
        mix = self.user_mixes.get(mix_id)
        if mix is None:
            raise AmbientError("只能修改自己保存的搭配")
        updated = mix.clone()
        for key, value in changes.items():
            if hasattr(updated, key):
                setattr(updated, key, value)
        updated = updated.normalized_copy(self.sources)
        updated.id = mix_id
        updated.builtin = False
        self.user_mixes[mix_id] = updated
        self.persist()
        return updated.clone()

    def rename_user_mix(self, mix_id: str, name: str) -> AmbientMix:
        clean_name = (name or "").strip()[:MAX_MIX_NAME]
        if not clean_name:
            raise AmbientError("请填写搭配名称")
        for preset in self.catalog.presets:
            if preset.name.casefold() == clean_name.casefold():
                raise AmbientNameConflict(clean_name, preset.id, readonly=True)
        for mix in self.user_mixes.values():
            if mix.name.casefold() == clean_name.casefold() and mix.id != mix_id:
                raise AmbientNameConflict(clean_name, mix.id)
        return self.update_user_mix(mix_id, name=clean_name)

    def duplicate_user_mix(self, mix_id: str) -> AmbientMix:
        source = self.user_mixes.get(mix_id)
        if source is None:
            raise AmbientError("只能复制自己保存的搭配")
        clone = source.clone(fresh_uids=True, user=True)
        clone.name = self.unique_name(source.name + " 副本")
        self.user_mixes[clone.id] = clone
        self.persist()
        return clone

    def delete_user_mix(self, mix_id: str) -> bool:
        if mix_id not in self.user_mixes:
            return False
        self.user_mixes.pop(mix_id, None)
        self.favorites.discard(mix_id)
        self.persist()
        return True

    def toggle_favorite(self, mix_id: str) -> bool:
        if mix_id not in self.builtin_mixes and mix_id not in self.user_mixes:
            raise AmbientError("找不到这个搭配")
        if mix_id in self.favorites:
            self.favorites.remove(mix_id)
            active = False
        else:
            self.favorites.add(mix_id)
            active = True
        self.persist()
        return active

    # -------------------------------------------------------------- recordings
    @staticmethod
    def _suffix(path: Path) -> str:
        suffix = path.suffix.lower()
        if suffix not in ALLOWED_RECORDING_SUFFIXES:
            raise AmbientError("仅支持导入 WAV、FLAC、OGG 录音")
        return suffix

    def import_recording(self, path: Path | str, name: str | None = None) -> AmbientSource:
        source_path = Path(path)
        suffix = self._suffix(source_path)
        try:
            size = source_path.stat().st_size
        except OSError as exc:
            raise AmbientError("找不到这个录音文件") from exc
        if size <= 0 or size > MAX_IMPORT_BYTES:
            raise AmbientError("录音为空或超过 1 GB 导入上限")
        self.imports_dir.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(prefix=".import-", suffix=suffix, dir=self.imports_dir)
        os.close(handle)
        temporary = Path(temporary_name)
        try:
            with source_path.open("rb") as source, temporary.open("wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
            metadata = _validate_recording(temporary)
            digest = _sha256_file(temporary)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        for source_id, item in self.imports.items():
            relative = str(item.get("path", ""))
            stored = self.directory / Path(PurePosixPath(relative).parts[0], *PurePosixPath(relative).parts[1:])
            if str(item.get("sha256", "")) == digest and stored.is_file():
                temporary.unlink(missing_ok=True)
                return self.sources[source_id]
        filename = f"{digest[:20]}{suffix}"
        target_path = self.imports_dir / filename
        source_id = "imp-" + digest[:12]
        previous = self.imports.get(source_id)
        if previous is not None and previous.get("sha256") != digest:
            temporary.unlink(missing_ok=True)
            raise AmbientError("录音标识冲突，请选择其他录音")
        try:
            os.replace(temporary, target_path)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise AmbientError("无法复制录音到环境声目录") from exc
        title = (name or source_path.stem or "我的录音").strip()[:40] or "我的录音"
        entry = {
            "id": source_id,
            "name": title,
            "path": f"imports/{filename}",
            "sha256": digest,
            "original_name": source_path.name,
            "kind": "loop",
            "interval_min_s": 18.0,
            "interval_max_s": 45.0,
            **{key: metadata[key] for key in ("sample_rate", "channels", "frames", "duration_s")},
        }
        self.imports[source_id] = entry
        try:
            self._persist_imports()
        except OSError as exc:
            if previous is None:
                self.imports.pop(source_id, None)
            else:
                self.imports[source_id] = previous
            target_path.unlink(missing_ok=True)
            raise AmbientError("无法保存导入的录音，请检查数据目录的写入权限") from exc
        return self.sources[source_id]

    def recording_file(self, source_id: str) -> Path | None:
        source = self.sources.get(source_id)
        if source is None:
            return None
        if source.builtin:
            if source.procedural:
                return None
            directory = package_asset("ambient") / "sources" / source_id
            if source.is_event:
                files = sorted(directory.glob("event_*.ogg"))
                return files[0] if files else None
            candidate = directory / "loop.ogg"
            return candidate if candidate.is_file() else None
        raw = self.imports.get(source_id)
        if raw is None:
            return None
        relative = PurePosixPath(str(raw.get("path", "")))
        if relative.is_absolute() or ".." in relative.parts or not relative.parts or relative.parts[0] != "imports":
            return None
        path = (self.directory / Path(*relative.parts)).resolve()
        if not path.is_relative_to(self.directory.resolve()):
            return None
        return path

    def event_files(self, source_id: str) -> list[Path]:
        source = self.sources.get(source_id)
        if source is None or source.procedural:
            return []
        if not source.builtin:
            path = self.recording_file(source_id)
            return [path] if path is not None and path.is_file() else []
        directory = package_asset("ambient") / "sources" / source_id
        return sorted(path for path in directory.glob("event_*.ogg") if path.is_file())

    def missing_builtin_ids(self) -> list[str]:
        missing = []
        for source in self.catalog.sources:
            if source.procedural:
                continue
            if source.is_event:
                if len(self.event_files(source.id)) < source.variants:
                    missing.append(source.id)
            elif self.recording_file(source.id) is None:
                missing.append(source.id)
        return missing

    def relink_recording(self, layer: AmbientLayer, path: Path | str, *, accept_any_name: bool = False) -> AmbientLayer:
        """Import a replacement and point one layer at it.

        A new content-addressed recording is created first, so a failed relink
        never destroys the original reference or other layers using it.
        """
        self._suffix(Path(path))
        # Validate before mutating the layer.  The stored name intentionally
        # follows the replacement file, making missing/relinked sources clear.
        previous = self.imports.get(layer.source, {}).get("name") if layer.source in self.imports else None
        source = self.import_recording(path, previous if previous and accept_any_name else None)
        layer.source = source.id
        layer.mode = "loop"
        layer.interval_min_s = layer.interval_max_s = None
        return layer

    # --------------------------------------------------------------- archives
    def export_mix(self, mix_id: str, path: Path | str, *, include_recordings: bool = True) -> Path:
        mix = self.get_mix(mix_id)
        if mix is None:
            raise AmbientError("找不到要导出的搭配")
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        clean = mix.normalized_copy(self.sources)
        # Recipes travel as values; builtin recipes are never overwritten on import.
        exported = clean.clone()
        exported.id = "mix-" + uuid.uuid4().hex[:12] if not clean.id.startswith("mix-") else clean.id
        exported.builtin = False
        recordings: list[dict[str, Any]] = []
        entries: set[str] = set()
        for layer in exported.layers:
            if layer.source in self.builtin_sources or layer.source in entries:
                continue
            raw = self.imports.get(layer.source)
            file_path = self.recording_file(layer.source)
            if raw is None or file_path is None or not file_path.is_file():
                if include_recordings:
                    raise AmbientError(f"声源“{self.sources.get(layer.source, AmbientSource(layer.source, layer.source, 'loop')).name}”的文件缺失，无法导出")
                continue
            if include_recordings:
                entry = f"recordings/{layer.source}{file_path.suffix.lower()}"
                recordings.append(
                    {
                        "source": layer.source,
                        "entry": entry,
                        "name": raw.get("name") or "我的录音",
                        "sha256": raw.get("sha256", ""),
                        "kind": raw.get("kind", "loop"),
                        "interval_min_s": raw.get("interval_min_s", 18.0),
                        "interval_max_s": raw.get("interval_max_s", 45.0),
                    }
                )
                entries.add(layer.source)
        manifest = {
            "kind": ARCHIVE_KIND,
            "version": ARCHIVE_VERSION,
            "mixes": [exported.to_dict()],
            "recordings": recordings,
        }
        temporary = target.with_name("." + target.name + ".ambient-export.tmp")
        try:
            with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=6) as archive:
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                for item in recordings:
                    file_path = self.recording_file(item["source"])
                    assert file_path is not None
                    archive.write(file_path, item["entry"])
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    @staticmethod
    def _safe_archive_name(name: str) -> PurePosixPath:
        if "\\" in name or name.startswith("/") or re.match(r"^[a-zA-Z]:", name):
            raise AmbientError("搭配包包含不安全的路径")
        relative = PurePosixPath(name)
        if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
            raise AmbientError("搭配包包含越界路径")
        return relative

    def import_mix_archive(self, path: Path | str, *, conflict: str = "rename") -> list[AmbientMix]:
        """Validate the whole archive in staging, then commit imported recipes."""

        archive_path = Path(path)
        if conflict not in {"rename", "overwrite", "reject"}:
            raise AmbientError("未知的重名处理方式")
        staging_root = self.directory
        staging_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".mix-import-", dir=staging_root))
        created_files: list[Path] = []
        old_imports = copy.deepcopy(self.imports)
        old_mixes = copy.deepcopy(self.user_mixes)
        old_favorites = set(self.favorites)
        try:
            try:
                archive = ZipFile(archive_path, "r")
            except (OSError, BadZipFile) as exc:
                raise AmbientError("这个文件不是有效的 Merodita 环境声搭配包") from exc
            with archive:
                infos = archive.infolist()
                if len(infos) > MAX_ARCHIVE_ENTRIES:
                    raise AmbientError("搭配包条目过多")
                if sum(info.file_size for info in infos) > MAX_ARCHIVE_UNCOMPRESSED:
                    raise AmbientError("搭配包展开后过大")
                names: dict[str, Any] = {}
                for info in infos:
                    relative = self._safe_archive_name(info.filename)
                    key = relative.as_posix()
                    if key in names or info.flag_bits & 0x1:
                        raise AmbientError("搭配包包含重复或加密条目")
                    if info.is_dir():
                        continue
                    if info.file_size > MAX_IMPORT_BYTES:
                        raise AmbientError("搭配包内的单个文件过大")
                    # Compression ratio guard for expansion bombs.
                    if info.compress_size > 0 and info.file_size / info.compress_size > 2000:
                        raise AmbientError("搭配包压缩比例异常")
                    names[key] = info
                if "manifest.json" not in names:
                    raise AmbientError("搭配包缺少 manifest.json")
                try:
                    manifest = json.loads(archive.read(names["manifest.json"]).decode("utf-8"))
                except (ValueError, UnicodeError) as exc:
                    raise AmbientError("搭配包清单无法读取") from exc
                if not isinstance(manifest, dict) or manifest.get("kind") != ARCHIVE_KIND:
                    raise AmbientError("不是 Merodita 环境声搭配包")
                if manifest.get("version") != ARCHIVE_VERSION:
                    raise AmbientError("不支持这个搭配包版本")
                raw_mixes = manifest.get("mixes")
                raw_recordings = manifest.get("recordings", [])
                if not isinstance(raw_mixes, list) or not raw_mixes or len(raw_mixes) > 100:
                    raise AmbientError("搭配包没有可导入的搭配")
                if not isinstance(raw_recordings, list) or len(raw_recordings) > 50:
                    raise AmbientError("搭配包录音清单无效")
                imported_temp: dict[str, dict[str, Any]] = {}
                for spec in raw_recordings:
                    if not isinstance(spec, dict):
                        raise AmbientError("录音清单格式错误")
                    sid = str(spec.get("source", ""))
                    if not self._safe_import_id(sid) or sid in imported_temp:
                        raise AmbientError("录音标识无效或重复")
                    entry = self._safe_archive_name(str(spec.get("entry", "")))
                    if len(entry.parts) != 2 or entry.parts[0] != "recordings":
                        raise AmbientError("录音条目越界")
                    key = entry.as_posix()
                    if key not in names:
                        raise AmbientError("搭配包缺少清单所列的录音")
                    orig_name = Path(str(spec.get("name") or "我的录音")).name[:40] or "我的录音"
                    ext = Path(orig_name).suffix.lower() or ".wav"
                    staged = staging / f"{sid}{ext if ext in ALLOWED_RECORDING_SUFFIXES else '.wav'}"
                    digest = hashlib.sha256()
                    with archive.open(names[key]) as source, staged.open("wb") as target:
                        while True:
                            block = source.read(1024 * 1024)
                            if not block:
                                break
                            digest.update(block)
                            target.write(block)
                    got = digest.hexdigest()
                    if spec.get("sha256") and got != str(spec["sha256"]):
                        raise AmbientError("搭配包内录音校验失败")
                    metadata = _validate_recording(staged)
                    kind = str(spec.get("kind", "loop") or "loop")
                    imported_temp[sid] = {
                        "id": sid,
                        "name": orig_name,
                        "sha256": got,
                        "kind": kind if kind in {"loop", "random"} else "loop",
                        "interval_min_s": _finite_float(spec.get("interval_min_s"), MIN_INTERVAL_S, MAX_INTERVAL_S, 18.0),
                        "interval_max_s": _finite_float(spec.get("interval_max_s"), MIN_INTERVAL_S, MAX_INTERVAL_S, 45.0),
                        "entry_info": names[key],
                        "sample_rate": metadata["sample_rate"],
                        "channels": metadata["channels"],
                        "frames": metadata["frames"],
                        "duration_s": metadata["duration_s"],
                    }
                sources_for_import = dict(self.builtin_sources)
                for sid, item in imported_temp.items():
                    sources_for_import[sid] = AmbientSource(
                        id=sid, name=item["name"], kind=item["kind"], builtin=False
                    )
                prepared: list[AmbientMix] = []
                for raw in raw_mixes:
                    raw_dict = dict(raw) if isinstance(raw, dict) else {}
                    raw_dict["builtin"] = False
                    candidate = AmbientMix.from_dict(raw_dict, sources_for_import, list(self.catalog.categories))
                    for layer in candidate.layers:
                        if layer.source in imported_temp:
                            if layer.source not in self.imports and not self._safe_import_id(layer.source):
                                raise AmbientError("录音标识无效")
                    prepared.append(candidate.normalized_copy(sources_for_import))
            # Commit recordings only after every byte and recipe passed checks.
            self.imports_dir.mkdir(parents=True, exist_ok=True)
            for sid, item in imported_temp.items():
                existing = self.imports.get(sid)
                if existing and existing.get("sha256") != item["sha256"]:
                    raise AmbientError("搭配包的录音标识与本地录音冲突")
                current_file = self.recording_file(sid) if existing else None
                if current_file is not None and current_file.is_file():
                    continue
                ext = Path(item["name"]).suffix.lower()
                filename = f"{sid}-{item['sha256'][:10]}{ext if ext in ALLOWED_RECORDING_SUFFIXES else '.wav'}"
                destination = self.imports_dir / filename
                staged = staging / f"{sid}{ext if ext in ALLOWED_RECORDING_SUFFIXES else '.wav'}"
                os.replace(staged, destination)
                created_files.append(destination)
                self.imports[sid] = {
                    "id": sid,
                    "name": item["name"],
                    "path": f"imports/{filename}",
                    "sha256": item["sha256"],
                    "original_name": item["name"],
                    "kind": item["kind"],
                    "interval_min_s": item["interval_min_s"],
                    "interval_max_s": item["interval_max_s"],
                    **{key: item[key] for key in ("sample_rate", "channels", "frames", "duration_s")},
                }
            committed: list[AmbientMix] = []
            for candidate in prepared:
                existing = self.user_mixes.get(candidate.id)
                builtin_owner = next(
                    (mix for mix in self.catalog.presets if mix.name.casefold() == candidate.name.casefold()),
                    None,
                )
                if builtin_owner is not None and conflict != "rename":
                    raise AmbientNameConflict(candidate.name, builtin_owner.id, readonly=True)
                name_owner = next(
                    (mix for mix in self.user_mixes.values() if mix.name.casefold() == candidate.name.casefold()),
                    None,
                )
                if conflict == "overwrite" and name_owner is not None:
                    candidate.id = name_owner.id
                    self.user_mixes[candidate.id] = candidate
                elif (existing is not None or name_owner is not None) and conflict == "reject":
                    raise AmbientNameConflict(candidate.name, (name_owner or existing).id)  # type: ignore[union-attr]
                else:
                    if existing is not None or name_owner is not None or candidate.id in self.builtin_mixes:
                        candidate.id = "mix-" + uuid.uuid4().hex[:12]
                        candidate.name = self.unique_name(candidate.name)
                    self.user_mixes[candidate.id] = candidate
                candidate.builtin = False
                committed.append(candidate.clone())
            self._persist_imports()
            try:
                self.persist()
            except OSError:
                self.imports = old_imports
                self._persist_imports()
                raise
            return committed
        except Exception:
            self.imports = old_imports
            self.user_mixes = old_mixes
            self.favorites = old_favorites
            for created in created_files:
                created.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"
