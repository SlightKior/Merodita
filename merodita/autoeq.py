"""AutoEQ 预载与在线曲线目录。"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .paths import AppPaths, package_asset

REPO = "jaakkopasanen/AutoEq"
BRANCH = "master"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/"
TREE_URL = f"https://api.github.com/repos/{REPO}/git/trees/{BRANCH}?recursive=1"

KNOWN_BRAND_PREFIXES = {
    "sennheiser": "Sennheiser",
    "beyerdynamic": "Beyerdynamic",
    "akg": "AKG",
    "tanchjim": "Tanchjim",
    "moondrop": "Moondrop",
    "hifiman": "HiFiMan",
    "sony": "Sony",
}
SOURCE_LABELS = {
    "rtings": "Rtings",
    "Rtings": "Rtings",
    "oratory1990": "oratory1990",
    "Innerfidelity": "Innerfidelity",
}


@dataclass
class AutoEQEntry:
    id: str
    brand: str
    model: str
    source: str
    source_label: str
    rig: str
    repo_path: str
    download_url: str
    category: str = "over-ear"
    curve_path: Path | None = None
    preloaded: bool = False
    downloaded: bool = False

    @property
    def measurement_label(self) -> str:
        return f"{self.source_label} / {self.rig}" if self.rig else self.source_label

    @property
    def local(self) -> bool:
        return self.curve_path is not None and self.curve_path.exists()

    @property
    def search_text(self) -> str:
        return f"{self.brand} {self.model} {self.source_label} {self.rig}".lower()


@dataclass
class AutoEQIndexInfo:
    count: int = 0
    tree_sha: str = ""
    retrieved_at: str = ""
    missing_brands: list[str] | None = None


def _source_label(source: str) -> str:
    return SOURCE_LABELS.get(source, source)


def _entry_from_path(path: str) -> dict | None:
    parts = path.split("/")
    if len(parts) < 5 or parts[0] != "measurements":
        return None
    if not path.lower().endswith(".csv") or "/data/over-ear/" not in path:
        return None
    source = parts[1]
    model = Path(parts[-1]).stem
    rig = " / ".join(parts[4:-1])
    brand = ""
    for prefix, display in KNOWN_BRAND_PREFIXES.items():
        if model.lower().startswith(prefix + " "):
            brand = display
            break
    if not brand:
        brand = model.split(" ", 1)[0]
    entry_id = hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]
    return {
        "id": entry_id,
        "brand": brand,
        "model": model,
        "source": source,
        "source_label": _source_label(source),
        "rig": rig,
        "category": "over-ear",
        "repo_path": path,
        "download_url": RAW_BASE + urllib.parse.quote(path, safe="/"),
    }


class AutoEQService:
    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.assets_dir = package_asset("autoeq")
        self.local_dir = paths.autoeq_dir
        self.local_dir.mkdir(parents=True, exist_ok=True)
        (self.local_dir / "curves").mkdir(parents=True, exist_ok=True)
        self._seed_entries: list[AutoEQEntry] = []
        self._index_entries: list[AutoEQEntry] = []
        self._downloaded_entries: list[AutoEQEntry] = []
        self._local_by_path: dict[str, AutoEQEntry] = {}
        self.info = AutoEQIndexInfo()
        self._load()

    def _load(self) -> None:
        self._seed_entries = []
        self._index_entries = []
        self._downloaded_entries = []
        self._local_by_path = {}
        catalog_path = self.assets_dir / "catalog.json"
        if catalog_path.exists():
            payload = self._read_json(catalog_path)
            self.info.missing_brands = list(payload.get("missing_brands", []))
            for raw in payload.get("entries", []):
                entry = self._entry_from_raw(raw, base=self.assets_dir)
                if entry is not None:
                    entry.preloaded = True
                    self._seed_entries.append(entry)
        index_path = self.local_dir / "online_index.json"
        if not index_path.exists():
            index_path = self.assets_dir / "index.json"
        if index_path.exists():
            payload = self._read_json(index_path)
            self.info.count = int(payload.get("count", 0))
            self.info.tree_sha = str(payload.get("tree_sha", ""))
            self.info.retrieved_at = str(payload.get("retrieved_at", ""))
            for raw in payload.get("entries", []):
                entry = self._entry_from_raw(raw)
                if entry is not None:
                    self._index_entries.append(entry)
        local_catalog = self.local_dir / "catalog.json"
        if local_catalog.exists():
            payload = self._read_json(local_catalog)
            for raw in payload.get("entries", []):
                entry = self._entry_from_raw(raw, base=self.local_dir)
                if entry is not None:
                    entry.downloaded = True
                    self._downloaded_entries.append(entry)
        # 同一条曲线只保留一份；预载数据优先。
        for entry in [*self._seed_entries, *self._downloaded_entries]:
            self._local_by_path.setdefault(entry.repo_path, entry)
        for entry in self._index_entries:
            local = self._local_by_path.get(entry.repo_path)
            if local is not None:
                entry.curve_path = local.curve_path
                entry.preloaded = local.preloaded
                entry.downloaded = local.downloaded
        for entry in self._downloaded_entries:
            self._local_by_path.setdefault(entry.repo_path, entry)

    def _entry_from_raw(self, raw: dict, base: Path | None = None) -> AutoEQEntry | None:
        try:
            curve_file = raw.get("curve_file")
            curve_path = base / curve_file if base is not None and curve_file else None
            return AutoEQEntry(
                id=str(raw["id"]),
                brand=str(raw["brand"]),
                model=str(raw["model"]),
                source=str(raw["source"]),
                source_label=str(raw.get("source_label") or raw["source"]),
                rig=str(raw.get("rig", "")),
                repo_path=str(raw["repo_path"]),
                download_url=str(raw.get("download_url") or (RAW_BASE + raw["repo_path"])),
                category=str(raw.get("category") or "over-ear"),
                curve_path=curve_path,
                downloaded=bool(curve_file),
            )
        except (KeyError, TypeError):
            return None

    @staticmethod
    def _read_json(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def local_entries(self) -> list[AutoEQEntry]:
        return sorted(
            self._local_by_path.values(),
            key=lambda item: (item.brand.lower(), item.model.lower(), item.source_label.lower()),
        )

    def all_entries(self) -> list[AutoEQEntry]:
        merged: dict[str, AutoEQEntry] = {}
        for entry in self._index_entries:
            merged[entry.repo_path] = entry
        for entry in self._local_by_path.values():
            merged.setdefault(entry.repo_path, entry)
        return sorted(
            merged.values(),
            key=lambda item: (item.brand.lower(), item.model.lower(), item.source_label.lower()),
        )

    def search(
        self,
        query: str = "",
        brand: str = "",
        *,
        include_all: bool = False,
    ) -> list[AutoEQEntry]:
        entries = self.all_entries() if include_all else self.local_entries()
        brand_lower = brand.strip().lower()
        tokens = [token for token in query.lower().split() if token]
        result: list[AutoEQEntry] = []
        for entry in entries:
            if brand_lower and entry.brand.lower() != brand_lower:
                continue
            if tokens and not all(token in entry.search_text for token in tokens):
                continue
            result.append(entry)
        return result

    def _local_catalog_payload(self) -> dict:
        entries: list[dict] = []
        existing = self.local_dir / "catalog.json"
        if existing.exists():
            entries = list(self._read_json(existing).get("entries", []))
        by_path = {str(item.get("repo_path")): item for item in entries if item is not None}
        for entry in self._downloaded_entries:
            raw = self._entry_to_raw(entry)
            raw["curve_file"] = f"curves/{entry.id}.csv"
            by_path[entry.repo_path] = raw
        result = list(by_path.values())
        result.sort(
            key=lambda item: (
                str(item.get("brand", "")).lower(),
                str(item.get("model", "")).lower(),
                str(item.get("source_label", "")).lower(),
            )
        )
        return {
            "repo": REPO,
            "branch": BRANCH,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "entries": result,
        }

    @staticmethod
    def _entry_to_raw(entry: AutoEQEntry) -> dict:
        return {
            "id": entry.id,
            "brand": entry.brand,
            "model": entry.model,
            "source": entry.source,
            "source_label": entry.source_label,
            "rig": entry.rig,
            "category": entry.category,
            "repo_path": entry.repo_path,
            "download_url": entry.download_url,
        }

    def download(self, entry: AutoEQEntry) -> Path:
        """把一条在线曲线下载到本地 AutoEQ 库。"""
        if entry.local and entry.curve_path is not None:
            return entry.curve_path
        destination = self.local_dir / "curves" / f"{entry.id}.csv"
        if destination.exists() and destination.stat().st_size > 0:
            entry.curve_path = destination
            entry.downloaded = True
            self._remember_download(entry)
            return destination
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    entry.download_url, headers={"User-Agent": "Merodita-AutoEQ"}
                )
                with urllib.request.urlopen(request, timeout=45) as response:
                    data = response.read()
                if not data:
                    raise RuntimeError("AutoEQ 返回了空文件")
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_suffix(".part")
                temporary.write_bytes(data)
                temporary.replace(destination)
                entry.curve_path = destination
                entry.downloaded = True
                self._remember_download(entry)
                return destination
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(1.0 + attempt)
        raise RuntimeError(f"下载 AutoEQ 曲线失败：{entry.model}\n{last_error}")

    def _remember_download(self, entry: AutoEQEntry) -> None:
        if all(item.repo_path != entry.repo_path for item in self._downloaded_entries):
            self._downloaded_entries.append(entry)
        self._local_by_path[entry.repo_path] = entry
        payload = self._local_catalog_payload()
        (self.local_dir / "catalog.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def refresh_online_index(self) -> AutoEQIndexInfo:
        """从 GitHub 拉取最新的 AutoEQ 头戴式目录。"""
        request = urllib.request.Request(
            TREE_URL,
            headers={
                "User-Agent": "Merodita-AutoEQ",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(request, timeout=180) as response:
            tree = json.loads(response.read())
        raw_entries = []
        for item in tree.get("tree", []):
            if item.get("type") != "blob":
                continue
            entry = _entry_from_path(str(item.get("path", "")))
            if entry is not None:
                raw_entries.append(entry)
        raw_entries.sort(
            key=lambda item: (
                str(item["brand"]).lower(),
                str(item["model"]).lower(),
                str(item["source"]).lower(),
            )
        )
        payload = {
            "repo": REPO,
            "branch": BRANCH,
            "tree_sha": str(tree.get("sha", "")),
            "category": "over-ear",
            "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "count": len(raw_entries),
            "entries": raw_entries,
        }
        (self.local_dir / "online_index.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._index_entries = []
        for raw in raw_entries:
            entry = self._entry_from_raw(raw)
            if entry is None:
                continue
            local = self._local_by_path.get(entry.repo_path)
            if local is not None:
                entry.curve_path = local.curve_path
                entry.preloaded = local.preloaded
                entry.downloaded = local.downloaded
            self._index_entries.append(entry)
        self.info.count = len(self._index_entries)
        self.info.tree_sha = str(tree.get("sha", ""))
        self.info.retrieved_at = str(payload["retrieved_at"])
        return self.info
