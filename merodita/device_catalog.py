"""Read-only catalog for the six-slot device flavour chain.

The SVG artwork and display names come from the supplied ``manifest.json``.
The intentionally creative tone targets live in the separate ``profiles.json``
table.  Nothing in these files is executable plugin code.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .paths import package_asset

logger = logging.getLogger(__name__)

DEVICE_SLOTS = ("source", "digital", "dac", "interconnect", "amp", "headphone")
SLOT_LABELS = {
    "source": "音源",
    "digital": "数字线",
    "dac": "解码器",
    "interconnect": "模拟线",
    "amp": "耳放",
    "headphone": "耳机线",
}
SLOT_GROUPS = {
    "source": {"source"},
    "digital": {"digital"},
    "dac": {"dac"},
    "interconnect": {"interconnect"},
    "amp": {"amp", "opamp", "tube"},
    "headphone": {"headphone"},
}


class DeviceCatalogError(RuntimeError):
    pass


@dataclass(frozen=True)
class DeviceItem:
    id: str
    slot: str
    group: str
    name: str
    file: str
    asset_path: Path
    tone_db: tuple[float, float, float]
    extra_peaks: tuple[tuple[float, float, float], ...]
    h2_percent: float
    h3_percent: float
    description: str
    amp_class: str | None = None
    amp_device: str | None = None
    creative_micro_eq: bool = False


@dataclass(frozen=True)
class DeviceCatalog:
    items: tuple[DeviceItem, ...]
    eq: dict[str, dict[str, float]]
    defaults: dict[str, str]
    amp_compatibility: dict[str, tuple[str, ...]]
    disclaimer: str
    by_id: dict[str, DeviceItem] = field(init=False, repr=False, compare=False)
    items_by_slot: dict[str, tuple[DeviceItem, ...]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_id = {item.id: item for item in self.items}
        object.__setattr__(self, "by_id", by_id)
        object.__setattr__(self, "items_by_slot", {
            slot: tuple(item for item in self.items if item.slot == slot)
            for slot in DEVICE_SLOTS
        })

    @property
    def count(self) -> int:
        return len(self.items)

    def get(self, item_id: str) -> DeviceItem | None:
        return self.by_id.get(item_id)

    def default_item(self, slot: str) -> DeviceItem:
        item = self.by_id.get(self.defaults.get(slot, ""))
        if item is None or item.slot != slot:
            raise DeviceCatalogError(f"器材清单缺少 {slot} 的默认项")
        return item

    def options(self, slot: str) -> tuple[DeviceItem, ...]:
        return self.items_by_slot[slot]


def _required_number(
    value, field: str, source: str, min_value: float = -12.0, max_value: float = 12.0
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DeviceCatalogError(f"{source}: {field} 不是数字")
    number = float(value)
    if not (min_value <= number <= max_value) or number != number:
        raise DeviceCatalogError(f"{source}: {field} 超出安全范围")
    return number


def _optional_harmonic(value, field: str, source: str) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DeviceCatalogError(f"{source}: {field} 不是数字")
    number = float(value)
    if not (0.0 <= number <= 10.0):
        raise DeviceCatalogError(f"{source}: {field} 超出安全范围")
    return number


def load_device_catalog(resource_dir: Path | str | None = None) -> DeviceCatalog:
    """Load and validate the packaged device catalog.

    The argument is useful for tests.  Application code uses the package
    resource directory, which is the same directory in source and in PyInstaller
    builds because ``merodita/assets`` is bundled with ``--add-data``.
    """

    root = Path(resource_dir) if resource_dir is not None else package_asset("devices")
    return _load_device_catalog_cached(str(root.resolve()))


@lru_cache(maxsize=4)
def _load_device_catalog_cached(root_text: str) -> DeviceCatalog:
    root = Path(root_text)
    manifest_path = root / "manifest.json"
    profiles_path = root / "profiles.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        profiles = json.loads(profiles_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise DeviceCatalogError(f"无法读取器材素材清单：{exc}") from exc

    raw_items = manifest.get("items")
    raw_profiles = profiles.get("items")
    if not isinstance(raw_items, list) or not isinstance(raw_profiles, dict):
        raise DeviceCatalogError("器材素材清单结构无效")

    eq_raw = profiles.get("eq", {})
    eq: dict[str, dict[str, float]] = {}
    try:
        for name in ("low", "mid", "high"):
            row = eq_raw[name]
            freq = float(row["frequency_hz"])
            q = float(row["q"])
            if not (20.0 <= freq <= 20000.0 and 0.1 <= q <= 10.0):
                raise ValueError
            eq[name] = {"frequency_hz": freq, "q": q}
        for key, row in eq_raw.items():
            if key not in eq:
                freq = float(row["frequency_hz"])
                q = float(row["q"])
                if not (20.0 <= freq <= 20000.0 and 0.1 <= q <= 10.0):
                    raise ValueError
                eq[key] = {"frequency_hz": freq, "q": q}
    except (KeyError, TypeError, ValueError) as exc:
        raise DeviceCatalogError("器材 EQ 配置无效") from exc

    defaults_raw = profiles.get("default_items", {})
    defaults = {slot: str(defaults_raw.get(slot, "")) for slot in DEVICE_SLOTS}
    items: list[DeviceItem] = []
    seen: set[str] = set()
    for raw in raw_items:
        try:
            item_id = str(raw["id"])
            group = str(raw["group"])
            name = str(raw["name"])
            file = str(raw["file"])
            slot = next((s for s, groups in SLOT_GROUPS.items() if group in groups), None)
            if slot is None:
                raise DeviceCatalogError(f"{item_id}: 未知素材组 {group}")
            if item_id in seen:
                raise DeviceCatalogError(f"清单 ID 重复：{item_id}")
            seen.add(item_id)
            relative = Path(file)
            if relative.is_absolute() or ".." in relative.parts:
                raise DeviceCatalogError(f"{item_id}: 素材路径不安全")
            profile = raw_profiles.get(item_id)
            if not isinstance(profile, dict):
                raise DeviceCatalogError(f"{item_id}: 缺少调音配置")
            tone_raw = profile.get("tone_db")
            if not isinstance(tone_raw, list) or len(tone_raw) != 3:
                raise DeviceCatalogError(f"{item_id}: tone_db 无效")
            tone = tuple(_required_number(value, "tone_db", item_id) for value in tone_raw)
            peaks: list[tuple[float, float, float]] = []
            for peak in profile.get("extra_peaks", []) or []:
                if not isinstance(peak, list) or len(peak) != 3:
                    raise DeviceCatalogError(f"{item_id}: extra_peaks 无效")
                freq = _required_number(
                    peak[0], "extra_peaks.frequency", item_id, 20.0, 20000.0
                )
                gain = _required_number(peak[1], "extra_peaks.gain", item_id)
                q = _required_number(peak[2], "extra_peaks.q", item_id, 0.1, 10.0)
                if not (20.0 <= freq <= 20000.0 and 0.1 <= q <= 10.0):
                    raise DeviceCatalogError(f"{item_id}: extra_peaks 超出安全范围")
                peaks.append((freq, gain, q))
            h2_raw = profile.get("h2_percent")
            h3_raw = profile.get("h3_percent")
            h2 = _optional_harmonic(h2_raw, "h2_percent", item_id)
            h3 = _optional_harmonic(h3_raw, "h3_percent", item_id)
            if h2_raw is None and h3_raw is not None and h3 > 0:
                h2 = 0.0
            items.append(
                DeviceItem(
                    id=item_id,
                    slot=slot,
                    group=group,
                    name=name,
                    file=file,
                    asset_path=root / relative,
                    tone_db=tone,
                    extra_peaks=tuple(peaks),
                    h2_percent=h2,
                    h3_percent=h3,
                    description=str(profile.get("description", "")).strip(),
                    amp_class=str(profile["amp_class"]) if profile.get("amp_class") else None,
                    amp_device=str(profile["amp_device"]) if profile.get("amp_device") else None,
                    creative_micro_eq=bool(profile.get("creative_micro_eq", False)),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DeviceCatalogError(f"器材清单条目无效：{exc}") from exc

    missing_profiles = set(raw_profiles) - seen
    if missing_profiles:
        logger.warning("器材调音表含未知条目：%s", ", ".join(sorted(missing_profiles)))
    catalog = DeviceCatalog(
        items=tuple(items),
        eq=eq,
        defaults=defaults,
        amp_compatibility={
            str(k): tuple(str(v) for v in values)
            for k, values in (profiles.get("amp_compatibility") or {}).items()
        },
        disclaimer=str(profiles.get("disclaimer", "")),
    )
    # Check that each slot has its default and that item IDs are usable as
    # stable configuration keys.  Missing individual SVG files are not fatal:
    # the artwork widget records them and draws a text fallback.
    for slot in DEVICE_SLOTS:
        default = catalog.default_item(slot)
        if default.slot != slot:
            raise DeviceCatalogError(f"{slot} 默认项不在对应槽位")
    missing_files = [item.file for item in catalog.items if not item.asset_path.is_file()]
    if missing_files:
        logger.warning("器材 SVG 缺失 %d 个：%s", len(missing_files), ", ".join(missing_files[:8]))
    logger.info("器材清单加载完成：%d 项，6 槽", catalog.count)
    return catalog
