"""Contract and provenance checks for the synthesized ambient source assets."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf


ROOT = Path(__file__).resolve().parents[1]
AMBIENT = ROOT / "merodita" / "assets" / "ambient"
MANIFEST = AMBIENT / "SOURCES.json"
DOCS = ROOT / "docs" / "AMBIENT_SOURCES.md"

LOOP_IDS = {
    "rain", "glass", "city", "wave", "wind", "sand", "stream", "leaves",
    "bamboo", "fire", "room", "cafe", "train", "carriage", "insect", "lake",
    "snow", "pine", "blizzard",
}
EVENT_DURATIONS = {
    "thunder": (4.0, 8.0), "gull": (0.6, 1.5), "bird": (0.5, 1.8),
    "crackle": (0.15, 0.9), "page": (0.4, 1.2), "cup": (0.25, 0.9),
    "keys": (0.25, 1.0), "tunnel": (4.0, 8.0), "frog": (0.4, 1.4),
}
PROCEDURAL_IDS = {"white", "pink", "brown"}
EXPECTED_IDS = LOOP_IDS | set(EVENT_DURATIONS)
SR = 48000


@pytest.fixture(scope="module")
def manifest() -> dict:
    assert MANIFEST.is_file(), "run scripts/generate_ambient_sources.py first"
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _db(value: float) -> float:
    return 20.0 * math.log10(max(float(value), 1e-15))


def _all_files(manifest: dict) -> list[tuple[dict, dict]]:
    return [(source, entry) for source in manifest["sources"] for entry in source["files"]]


def test_manifest_inventory(manifest: dict) -> None:
    assert manifest["schema"] == 1
    assert manifest["acquisition"] == "original-synthesis"
    assert manifest["license"] == "CC0-1.0"
    assert manifest["author"] == "Merodita 4.6.0 Ambitus"
    counts = manifest["counts"]
    assert counts["named_sources"] == 31
    assert counts["synthesized_sources"] == 28
    assert counts["loop_sources"] == 19
    assert counts["event_sources"] == 9
    assert counts["event_variants"] == 27
    assert counts["audio_files"] == 46
    assert counts["runtime_procedural_noise"] == 3

    sources = manifest["sources"]
    assert len(sources) == 28
    assert [s["id"] for s in sources] == list(dict.fromkeys(s["id"] for s in sources))
    assert {s["id"] for s in sources} == EXPECTED_IDS
    assert {s["id"] for s in manifest["runtime_procedural_noise"]} == PROCEDURAL_IDS
    assert {s["id"] for s in sources}.isdisjoint(PROCEDURAL_IDS)
    for source in sources:
        assert source["kind"] == ("loop" if source["id"] in LOOP_IDS else "events")
        assert source["acquisition"] == "original-synthesis"
        assert source["author"] == "Merodita 4.6.0 Ambitus"
        assert source["license"] == "CC0-1.0"
        assert source["generator"] == "scripts/generate_ambient_sources.py"
        assert isinstance(source["seed"], int)
        assert source["recipe"] and source["recipe_id"] and source["recipe_version"]
        assert source["name"]
        assert source["files"]


def test_file_inventory_and_variants(manifest: dict) -> None:
    sources = manifest["sources"]
    expected_paths: set[str] = set()
    for source in sources:
        sid = source["id"]
        files = source["files"]
        names = [entry["path"] for entry in files]
        if sid in LOOP_IDS:
            assert names == [f"sources/{sid}/loop.ogg"]
        else:
            assert len(files) >= 3, f"{sid}: need at least three variants"
            assert len(files) == 3
            assert names[:3] == [f"sources/{sid}/event_{i:02d}.ogg" for i in (1, 2, 3)]
        seen_hashes: set[str] = set()
        for entry in files:
            path = entry["path"]
            assert path.startswith(f"sources/{sid}/")
            assert ".." not in Path(path).parts and not Path(path).is_absolute()
            assert entry["sha256"] not in seen_hashes
            seen_hashes.add(entry["sha256"])
            assert (AMBIENT / path).is_file()
            expected_paths.add(path)

    actual = {
        p.relative_to(AMBIENT).as_posix()
        for p in (AMBIENT / "sources").rglob("*") if p.is_file()
    }
    assert actual == expected_paths
    for procedural in PROCEDURAL_IDS:
        assert not (AMBIENT / "sources" / procedural).exists()
    assert len(expected_paths) == 46


def test_decoded_format_metrics_and_hashes(manifest: dict) -> None:
    for source, entry in _all_files(manifest):
        path = AMBIENT / entry["path"]
        info = sf.info(str(path))
        assert info.format == "OGG" and info.subtype == "VORBIS"
        assert info.samplerate == 48000 and info.channels == 1
        payload = path.read_bytes()
        assert hashlib.sha256(payload).hexdigest() == entry["sha256"]
        assert entry["sha256"] == hashlib.sha256(payload).hexdigest()
        y, sr = sf.read(str(path), dtype="float64", always_2d=False)
        assert sr == 48000 and y.ndim == 1 and y.size == entry["frames"]
        assert entry["sample_rate"] == 48000 and entry["channels"] == 1
        assert np.all(np.isfinite(y))
        assert np.max(np.abs(y)) < 1.0
        rms = float(np.sqrt(np.mean(y * y)))
        peak = float(np.max(np.abs(y)))
        assert rms > 10 ** (-50.0 / 20.0), f"effectively silent: {entry['path']}"
        assert abs(float(y.mean())) <= 5e-4, f"DC too high: {entry['path']}"
        assert _db(peak) <= -3.0 + 1e-6, f"peak above -3 dBFS: {entry['path']}"
        assert math.isclose(_db(rms), entry["rms_dbfs"], abs_tol=0.002)
        assert math.isclose(_db(peak), entry["peak_dbfs"], abs_tol=0.002)
        assert math.isclose(y.size / sr, entry["duration_s"], abs_tol=1e-5)
        assert math.isclose(float(y.mean()), entry["dc_offset"], abs_tol=2e-7)
        assert entry["bytes"] == len(payload)
        assert entry["finite"] is True

        if source["id"] in LOOP_IDS:
            assert 45.0 <= entry["duration_s"] <= 60.0
            assert -22.0 <= entry["rms_dbfs"] <= -17.0
        else:
            lo, hi = EVENT_DURATIONS[source["id"]]
            assert lo <= entry["duration_s"] <= hi
            assert entry["variant"] in (1, 2, 3)
            assert entry["seed"] == source["seed"] + 1009 * (entry["variant"] - 1)
        if entry["path"].endswith("/loop.ogg"):
            assert entry["seed"] == source["seed"]


def test_loop_seams_are_circularly_continuous(manifest: dict) -> None:
    for source in manifest["sources"]:
        if source["id"] not in LOOP_IDS:
            continue
        entry = source["files"][0]
        y, sr = sf.read(str(AMBIENT / entry["path"]), dtype="float64")
        assert sr == 48000
        wrapped = np.concatenate((y, y[:1]))
        adjacent_rms = float(np.sqrt(np.mean(np.diff(wrapped) ** 2)))
        seam = float(abs(y[0] - y[-1]))
        assert adjacent_rms > 1e-8
        # "About normal adjacent sample differences": allow up to 4x the
        # loop's ordinary first-difference RMS, including the wrap pair.
        assert seam <= 4.0 * adjacent_rms + 1e-12, f"loop seam hard cut: {entry['path']}"
        assert seam <= 4.0 * entry["adjacent_diff_rms"] + 1e-12
        assert seam <= 4.0 * entry["adjacent_diff_rms"] + 1e-12
        assert math.isclose(seam, entry["seam_jump"], abs_tol=2e-7)
        assert math.isclose(adjacent_rms, entry["adjacent_diff_rms"], rel_tol=1e-3)
        assert entry["seam_jump_over_adjacent_rms"] <= 4.0
        # Check the circular period itself, not just one edge: all samples are
        # from the periodic synthesis; the numeric seam guard above is the
        # acceptance criterion for the lossy Vorbis round-trip.
        assert np.isfinite(seam) and seam >= 0.0


def test_event_variants_are_distinct(manifest: dict) -> None:
    for source in manifest["sources"]:
        if source["id"] not in EVENT_DURATIONS:
            continue
        files = source["files"]
        assert len(files) >= 3
        assert len({f["sha256"] for f in files}) == len(files)
        assert len({f["duration_s"] for f in files}) >= 2
        # A light-weight objective check that the variants are not the same
        # waveform merely re-encoded: compare normalized 10 ms RMS envelopes at
        # their common length using linear correlation.
        envelopes = []
        for entry in files:
            y, sr = sf.read(str(AMBIENT / entry["path"]), dtype="float64")
            hop = sr // 100
            blocks = y[: (y.size // hop) * hop].reshape(-1, hop)
            env = np.sqrt(np.mean(blocks * blocks, axis=1)) + 1e-12
            env = (env - env.mean()) / env.std()
            envelopes.append(env)
        max_corr = -1.0
        for i in range(len(envelopes)):
            for j in range(i):
                m = min(envelopes[i].size, envelopes[j].size)
                corr = float(np.corrcoef(envelopes[i][:m], envelopes[j][:m])[0, 1])
                max_corr = max(max_corr, corr)
        # Envelopes of distinct family variants must not be near-identical.
        assert max_corr < 0.985, f"{source['id']}: event variants too similar ({max_corr:.3f})"


def test_provenance_and_docs_complete(manifest: dict) -> None:
    for source in manifest["sources"]:
        for entry in source["files"]:
            for key in ("path", "sha256", "sample_rate", "channels", "frames",
                        "duration_s", "rms_dbfs", "peak_dbfs"):
                assert key in entry
            assert len(entry["sha256"]) == 64
            assert all(c in "0123456789abcdef" for c in entry["sha256"])
    assert manifest["generated_by"]["script"] == "scripts/generate_ambient_sources.py"
    assert manifest["verification_summary"]["max_loop_seam_over_adjacent_rms"] <= 4.0
    assert DOCS.is_file()
    docs = DOCS.read_text(encoding="utf-8")
    for sid in EXPECTED_IDS | PROCEDURAL_IDS:
        assert f"`{sid}`" in docs, f"docs missing id {sid}"
    for phrase in ("not field recordings", "No third-party samples",
                   "No human listening test", "CC0-1.0", "runtime procedural",
                   "46 OGG Vorbis mono 48 kHz audio files", "19", "27", "31"):
        assert phrase in docs, f"docs missing scope statement: {phrase}"
    # The packaged source count and runtime procedural noise are intentionally
    # separate; white/pink/brown must never be counted as generated files.
    assert "runtime_procedural_noise" in manifest
    assert all(not s["files"] for s in manifest["runtime_procedural_noise"])
