"""从 AutoEQ 构建立即搜索用的目录，并预下载指定品牌头戴式曲线。

AutoEQ: https://github.com/jaakkopasanen/AutoEq
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = "jaakkopasanen/AutoEq"
BRANCH = "master"
TREE_URL = f"https://api.github.com/repos/{REPO}/git/trees/{BRANCH}?recursive=1"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/"

BRANDS = [
    ("Sennheiser", "Sennheiser"),
    ("Beyerdynamic", "Beyerdynamic"),
    ("AKG", "AKG"),
    ("Tanchjim", "Tanchjim"),
    ("Moondrop", "Moondrop"),
    ("HiFiMan", "HIFIMAN"),
    ("Sony", "Sony"),
]
BRAND_PREFIXES = {prefix.lower(): display for display, prefix in BRANDS}

# 同一型号在多个测量来源出现时，优先保留更常用的来源。
SOURCE_PRIORITY = [
    "oratory1990",
    "rtings",
    "Rtings",
    "Innerfidelity",
    "Super Review",
    "Headphone.com Legacy",
    "Kuulokenurkka",
    "Auriculares Argentina",
    "Filk",
    "kr0mka",
    "HypetheSonics",
    "DHRME",
    "Regan Cipher",
    "Kazi",
    "RikudouGoku",
    "ToneDeafMonk",
    "Jaytiss",
    "Harpo",
    "Bakkwatan",
    "Fahryst",
    "Hi End Portable",
]
SOURCE_PRIORITY_INDEX = {name: index for index, name in enumerate(SOURCE_PRIORITY)}
SOURCE_LABELS = {
    "rtings": "Rtings",
    "Rtings": "Rtings",
    "Innerfidelity": "Innerfidelity",
    "oratory1990": "oratory1990",
}


def fetch_tree() -> dict:
    request = urllib.request.Request(
        TREE_URL,
        headers={
            "User-Agent": "Merodita-AutoEQ-Catalog",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        return json.loads(response.read())


def raw_url(repo_path: str) -> str:
    return RAW_BASE + urllib.parse.quote(repo_path, safe="/")


def source_label(source: str) -> str:
    return SOURCE_LABELS.get(source, source)


def entry_from_path(path: str) -> dict | None:
    parts = path.split("/")
    if len(parts) < 5 or parts[0] != "measurements":
        return None
    if not path.lower().endswith(".csv") or "/data/over-ear/" not in path:
        return None
    source = parts[1]
    model = Path(parts[-1]).stem
    rig = " / ".join(parts[4:-1])
    brand = ""
    for prefix, display in BRAND_PREFIXES.items():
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
        "source_label": source_label(source),
        "rig": rig,
        "category": "over-ear",
        "repo_path": path,
        "download_url": raw_url(path),
    }


def requested_entries(index: list[dict]) -> list[dict]:
    selected: dict[str, dict] = {}
    for entry in index:
        if entry["brand"] not in {display for display, _ in BRANDS}:
            continue
        key = entry["model"].lower()
        priority = (
            SOURCE_PRIORITY_INDEX.get(entry["source"], 99),
            entry["source"],
            entry["rig"],
        )
        if key not in selected or priority < selected[key]["_priority"]:
            selected[key] = dict(entry, _priority=priority)
    result = sorted(
        selected.values(),
        key=lambda item: (item["brand"].lower(), item["model"].lower(), item["source"]),
    )
    for entry in result:
        entry.pop("_priority", None)
    return result


def download(entry: dict, destination: Path) -> None:
    if destination.exists() and destination.stat().st_size > 0:
        return
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                entry["download_url"], headers={"User-Agent": "Merodita-AutoEQ-Catalog"}
            )
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read()
            if not data:
                raise RuntimeError("empty response")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            return
        except Exception as exc:  # noqa: BLE001 - 记录并在稍后重试
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"下载失败：{entry['repo_path']}: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tree", type=Path, help="已经保存的 GitHub tree JSON")
    parser.add_argument("--assets", type=Path, default=Path("merodita/assets/autoeq"))
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    if args.tree:
        tree = json.loads(args.tree.read_text(encoding="utf-8"))
    else:
        tree = fetch_tree()
    all_paths = [
        item["path"]
        for item in tree.get("tree", [])
        if item.get("type") == "blob" and "/data/over-ear/" in item["path"]
    ]
    index: list[dict] = []
    for path in all_paths:
        entry = entry_from_path(path)
        if entry is not None:
            index.append(entry)
    index.sort(key=lambda item: (item["brand"].lower(), item["model"].lower(), item["source"]))
    if not index:
        raise SystemExit("没有在 AutoEQ tree 中找到头戴式曲线")

    selected = requested_entries(index)
    assets = args.assets.resolve()
    curves_dir = assets / "curves"
    curves_dir.mkdir(parents=True, exist_ok=True)

    failures: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(download, entry, curves_dir / f"{entry['id']}.csv"): entry
            for entry in selected
        }
        for future in concurrent.futures.as_completed(futures):
            entry = futures[future]
            try:
                future.result()
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{entry['repo_path']}: {exc}")
                print("FAIL", entry["repo_path"], exc, flush=True)
    if failures:
        print(f"有 {len(failures)} 条曲线下载失败，未写入目录。", flush=True)

    downloaded = [entry for entry in selected if (curves_dir / f"{entry['id']}.csv").exists()]
    for entry in downloaded:
        entry["curve_file"] = f"curves/{entry['id']}.csv"

    index_payload = {
        "repo": REPO,
        "branch": BRANCH,
        "tree_sha": tree.get("sha", ""),
        "category": "over-ear",
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(index),
        "entries": index,
    }
    catalog_payload = {
        "repo": REPO,
        "branch": BRANCH,
        "tree_sha": tree.get("sha", ""),
        "category": "over-ear",
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "brands": [display for display, _ in BRANDS],
        "count": len(downloaded),
        "missing_brands": [
            display
            for display, prefix in BRANDS
            if not any(entry["brand"] == display for entry in downloaded)
        ],
        "entries": downloaded,
    }
    (assets / "index.json").write_text(
        json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (assets / "catalog.json").write_text(
        json.dumps(catalog_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (assets / "README.md").write_text(
        "# AutoEQ 预载目录\n\n"
        "数据来自 https://github.com/jaakkopasanen/AutoEq （MIT License）。\n"
        "只包含 measurements/*/data/over-ear 下的头戴式测量。\n"
        "`index.json` 用于全量搜索，`catalog.json` 中的曲线已经预下载并随程序打包。\n",
        encoding="utf-8",
    )
    print(
        f"完成：全部头戴式 {len(index)} 条，预载 {len(downloaded)} 条，失败 {len(failures)} 条",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
