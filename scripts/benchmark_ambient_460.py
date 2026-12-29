"""Offline, reproducible callback benchmark for Merodita 4.6.0 Ambitus.

This exercises the exact ``AmbientAudioEngine.render`` used by PortAudio but
does not open or write to an audio device.  It is a CPU/memory/soak-equivalent
benchmark, not a claim of human listening or hardware latency measurement.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from merodita.ambient import AmbientLayer, AmbientMix, AmbientStore
from merodita.ambient_audio import AmbientAudioEngine


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def working_set_mb() -> float | None:
    if os.name != "nt":
        return None
    counters = _PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    try:
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            ctypes.c_ulong,
        ]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        if not psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            return None
        return round(counters.WorkingSetSize / 1024 / 1024, 2)
    except Exception:
        return None


def measure(engine: AmbientAudioEngine, blocks: int, frames: int) -> dict:
    out = np.zeros((frames, 2), dtype=np.float32)
    times = np.empty(blocks, dtype=np.float64)
    rss_before = working_set_mb()
    cpu_before = time.process_time()
    wall_before = time.perf_counter()
    for index in range(blocks):
        started = time.perf_counter()
        engine.render(out, music_playing=True)
        times[index] = (time.perf_counter() - started) * 1000.0
    wall = time.perf_counter() - wall_before
    cpu = time.process_time() - cpu_before
    rss_after = working_set_mb()
    audio_seconds = blocks * frames / 48000.0
    return {
        "blocks": blocks,
        "frames_per_block": frames,
        "audio_seconds": round(audio_seconds, 3),
        "wall_seconds": round(wall, 3),
        "cpu_seconds": round(cpu, 3),
        "realtime_factor": round(audio_seconds / wall, 2),
        "cpu_percent_during_benchmark_wall": round(cpu / wall * 100.0, 2),
        "cpu_percent_of_realtime_audio": round(cpu / audio_seconds * 100.0, 3),
        "p50_ms": round(float(np.percentile(times, 50)), 5),
        "p90_ms": round(float(np.percentile(times, 90)), 5),
        "p99_ms": round(float(np.percentile(times, 99)), 5),
        "max_ms": round(float(np.max(times)), 5),
        "block_budget_ms": round(frames / 48000.0 * 1000.0, 3),
        "p99_budget_percent": round(float(np.percentile(times, 99)) / (frames / 48000.0 * 1000.0) * 100.0, 3),
        "peak_absolute_output": round(float(np.max(np.abs(out))), 6),
        "finite_output": bool(np.isfinite(out).all()),
        "rss_before_mb": rss_before,
        "rss_after_mb": rss_after,
        "rss_delta_mb": None if rss_before is None or rss_after is None else round(rss_after - rss_before, 2),
    }


def main() -> int:
    frames = 2048
    blocks = 42188  # 1800.021 s at 48 kHz
    profile = Path(tempfile.mkdtemp(prefix="merodita-ambient-benchmark-"))
    store = AmbientStore(profile)
    engine = AmbientAudioEngine(store)
    layer_ids = ("rain", "wave", "stream", "fire", "wind", "insect")
    pans = (-65, 48, -28, 36, -12, 68)
    layers = [
        AmbientLayer(source, level=100, pan=pan, uid=f"layer-bench-{index}")
        for index, (source, pan) in enumerate(zip(layer_ids, pans))
    ]
    soak = AmbientMix("mix-bench", "六层满量 30 分钟等效", 0, 100, layers)
    result: dict = {
        "description": "Offline callback timing/memory equivalent soak; no audio device opened.",
        "environment": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "logical_cpus": os.cpu_count(),
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "sqlite_etc": "existing Merodita dependencies",
        },
        "mix": {
            "master": soak.master,
            "layers": [{"source": layer.source, "level": layer.level, "pan": layer.pan} for layer in layers],
        },
        "ambient_off": {},
        "six_layers_full": {},
        "hundred_switches": {},
    }
    try:
        # Off baseline: an untouched ambient engine returns before allocating work.
        engine.set_mix(None, rate=48000)
        engine.wait_ready(1)
        result["ambient_off"] = measure(engine, blocks, frames)

        rss_start = working_set_mb()
        prep_started = time.perf_counter()
        engine.set_mix(soak, rate=48000, follow=False)
        ready = engine.wait_ready(30.0)
        prep_seconds = time.perf_counter() - prep_started
        prepared = engine.snapshot()
        result["six_layers_full"] = {
            "ready": ready,
            "prepare_wall_seconds": round(prep_seconds, 3),
            "rss_start_mb": rss_start,
            "snapshot_after_prepare": prepared,
            **measure(engine, blocks, frames),
        }
        result["six_layers_full"]["snapshot_after_soak"] = engine.snapshot()

        # Switch across all 36 built-in recipes three times (108 transitions),
        # rendering well past the 800 ms crossfade after every single change.
        baseline_rss = working_set_mb()
        switch_times = []
        max_states = 0
        warm_rss = None
        warm_snapshot = None
        for cycle in range(3):
            for preset in store.catalog.presets:
                started = time.perf_counter()
                engine.set_mix(preset, rate=48000, follow=False)
                if not engine.wait_ready(15.0):
                    raise RuntimeError(f"not ready: {preset.id}")
                switch_times.append((time.perf_counter() - started) * 1000.0)
                for _ in range(55):
                    out = np.zeros((frames, 2), dtype=np.float32)
                    engine.render(out, music_playing=True)
                max_states = max(max_states, engine.snapshot()["voice_states"])
            if cycle == 0:
                # First pass intentionally fills the bounded source cache.
                warm_rss = working_set_mb()
                warm_snapshot = engine.snapshot()
        snap = engine.snapshot()
        result["hundred_switches"] = {
            "transitions": len(switch_times),
            "cycles": 3,
            "ready_ms_p50": round(float(np.percentile(switch_times, 50)), 3),
            "ready_ms_p99": round(float(np.percentile(switch_times, 99)), 3),
            "ready_ms_max": round(float(np.max(switch_times)), 3),
            "baseline_rss_mb": baseline_rss,
            "rss_after_first_cycle_cache_warm_mb": warm_rss,
            "final_rss_mb": working_set_mb(),
            "rss_delta_last_two_cycles_mb": None if warm_rss is None or working_set_mb() is None else round(working_set_mb() - warm_rss, 2),
            "snapshot_after_first_cycle": warm_snapshot,
            "max_voice_states_after_fade": max_states,
            "snapshot_final": snap,
        }
    finally:
        engine.shutdown()
    output = ROOT / "docs" / "AMBIENT_460_BENCHMARK.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
