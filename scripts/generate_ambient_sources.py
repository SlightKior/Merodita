#!/usr/bin/env python3
"""Generate Merodita 4.6.0 Ambitus's original ambient source assets.

Only numpy, scipy and soundfile (already project dependencies) are used.  All
signals are synthesized from fixed PCG64 seeds; no samples are loaded.  Loop
material is built circularly: FFT-shaped noise, periodic envelopes, wrapped
impulses and circular convolution all respect the loop boundary before Vorbis
encoding.

Run from the repository root::

    .venv/Scripts/python.exe scripts/generate_ambient_sources.py

Outputs (and only these paths inside the repository):
    merodita/assets/ambient/sources/<id>/loop.ogg              (19 loops)
    merodita/assets/ambient/sources/<id>/event_0N.ogg         (9 x 3 events)
    merodita/assets/ambient/SOURCES.json
    docs/AMBIENT_SOURCES.md

The OGG Vorbis serial number chosen by libsndfile is not stable between runs.
We replace it with a fixed, sha256-derived serial and recompute the standard
Ogg CRC for every page.  No audio packets are changed by that normalization.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
import sys
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np
import soundfile as sf
from scipy import signal


ROOT = Path(__file__).resolve().parents[1]
AMBIENT_DIR = ROOT / "merodita" / "assets" / "ambient"
SOURCES_DIR = AMBIENT_DIR / "sources"
MANIFEST_PATH = AMBIENT_DIR / "SOURCES.json"
DOC_PATH = ROOT / "docs" / "AMBIENT_SOURCES.md"

SR = 48000
AUTHOR = "Merodita 4.6.0 Ambitus"
LICENSE = "CC0-1.0"
RECIPE_VERSION = "ambient-460-1"
COMPRESSION_LEVEL = 0.20  # libsndfile Vorbis VBR quality (higher = smaller)
OGG_CHUNK = 8192
EVENT_RMS_TARGET_DB = -20.0
EVENT_PEAK_CEILING_DB = -4.0

TAU = 2.0 * math.pi


# ---------------------------------------------------------------------------
# Source specification (order follows 声源清单.csv)
# ---------------------------------------------------------------------------

SPECS: list[dict] = [
    dict(id="rain", name="细雨", kind="loop", seed=4600101, seconds=52.0,
         recipe_id="rain.v1",
         recipe="Dense fine-drop ticks and softer low droplets over layered high-pass rain wash; slow breathing envelope."),
    dict(id="glass", name="雨敲玻璃", kind="loop", seed=4600102, seconds=50.0,
         recipe_id="glass.v1",
         recipe="Sparse damped glass-pane partials and short impact noise taps over a subdued wet rain bed."),
    dict(id="thunder", name="远雷", kind="events", seed=4600103,
         seconds=(5.0, 6.4, 7.4), recipe_id="thunder.v1",
         recipe="Distant rolling low-frequency noise in overlapping swell lobes, low turbulence, faint delayed mid tearing and soft crack."),
    dict(id="city", name="远处车流", kind="loop", seed=4600104, seconds=54.0,
         recipe_id="city.v1",
         recipe="Persistent low traffic rumble, soft mid wash and irregular wrapped vehicle pass-swishes with lagging tyre hiss."),
    dict(id="wave", name="海浪", kind="loop", seed=4600105, seconds=56.0,
         recipe_id="wave.v1",
         recipe="Seven varied surf swells: wrapped asymmetric low, body and foam envelopes over independent circular noise bands; foam lags the crest."),
    dict(id="wind", name="轻风", kind="loop", seed=4600106, seconds=50.0,
         recipe_id="wind.v1",
         recipe="Gentle three-band breeze with smooth circular gusts, soft fine texture and a weak slowly moving narrow soughing band."),
    dict(id="gull", name="海鸥", kind="events", seed=4600107,
         seconds=(1.02, 0.72, 1.38), recipe_id="gull.v1",
         recipe="Additive harmonic descending-call notes with nasal upper partials, low roughness, breath noise and curved amplitude/frequency contours."),
    dict(id="sand", name="潮水退沙", kind="loop", seed=4600108, seconds=48.0,
         recipe_id="sand.v1",
         recipe="Six receding swishes: smooth low-mid wash followed by lagging bright granular fizz from circular noise and wrapped tiny sand grains."),
    dict(id="stream", name="溪水", kind="loop", seed=4600109, seconds=52.0,
         recipe_id="stream.v1",
         recipe="Bright continuous flow noise with dense short up-chirping bubble resonances, low gurgles and fast bubbling amplitude texture."),
    dict(id="leaves", name="树叶", kind="loop", seed=4600110, seconds=48.0,
         recipe_id="leaves.v1",
         recipe="Gust-driven dry leaf rustle: circular band-noise texture plus many stored short papery flutter grains accepted in proportion to the gust envelope."),
    dict(id="bird", name="林鸟", kind="events", seed=4600111,
         seconds=(0.86, 1.32, 1.66), recipe_id="bird.v1",
         recipe="Melodic synthesized forest-bird whistles: ascending/descending glides, ornaments, a quick trill, breath noise and weak upper harmonics."),
    dict(id="bamboo", name="竹林风", kind="loop", seed=4600112, seconds=54.0,
         recipe_id="bamboo.v1",
         recipe="Bamboo-grove air and leaf rustle under gusts, with intermittent woody stick-slip creaks and hollow culm-like knocks."),
    dict(id="fire", name="炉火", kind="loop", seed=4600113, seconds=48.0,
         recipe_id="fire.v1",
         recipe="Warm low roar and flame flutter from band noise with slow and fast multiplying envelopes, soft hiss and sparse quiet embers."),
    dict(id="crackle", name="木柴爆裂", kind="events", seed=4600114,
         seconds=(0.24, 0.46, 0.82), recipe_id="crackle.v1",
         recipe="Wood pops built from damped low thump, band-limited crack, very short bright snap and weak woody modes; single, double and clustered pops."),
    dict(id="room", name="室内底声", kind="loop", seed=4600115, seconds=50.0,
         recipe_id="room.v1",
         recipe="Steady low HVAC noise, subdued mid and air bands with very small slow drift and a quiet stable mains-hum harmonic stack."),
    dict(id="page", name="翻书", kind="events", seed=4600116,
         seconds=(0.66, 0.90, 1.12), recipe_id="page.v1",
         recipe="Paper turns with separate low puff, paper body and crisp noise layers, different multi-point envelopes, and thresholded short fibre crackle grains."),
    dict(id="cafe", name="咖啡馆人声", kind="loop", seed=4600117, seconds=48.0,
         recipe_id="cafe.v1",
         recipe="Language-free synthetic babble: twelve randomized vowel-formant voice streams from harmonic buzz sources, diffuse circular-convolution reverb and soft room bed."),
    dict(id="cup", name="杯碟", kind="events", seed=4600118,
         seconds=(0.46, 0.66, 0.88), recipe_id="cup.v1",
         recipe="Ceramic cup/saucer contacts: inharmonic damped partials plus short bright contact bursts; single ping, cup-on-saucer double and multiple settling clinks."),
    dict(id="keys", name="键盘", kind="events", seed=4600119,
         seconds=(0.38, 0.60, 0.94), recipe_id="keys.v1",
         recipe="Mechanical-keyboard strokes: down-stroke click and plastic thock, then a lighter return click; single, four-key and longer typing runs with a spacebar."),
    dict(id="train", name="铁轨节奏", kind="loop", seed=4600120, seconds=52.0,
         recipe_id="train.v1",
         recipe="Periodic rail-joint clack doublets from damped low thuds, body and metallic modes over wheel rumble; wrapped 32-cycle schedule."),
    dict(id="carriage", name="车厢低鸣", kind="loop", seed=4600121, seconds=50.0,
         recipe_id="carriage.v1",
         recipe="Low rolling carriage drone: strong low rumble, weak drone harmonics, mid motor/body hum, air-conditioning hiss and gentle vibration flutter."),
    dict(id="tunnel", name="隧道风", kind="events", seed=4600122,
         seconds=(5.2, 6.6, 7.5), recipe_id="tunnel.v1",
         recipe="Long wind whooshes from smooth multi-point envelopes over broad noise bands and two banks of narrow bands crossfaded along moving formant trajectories."),
    dict(id="insect", name="夏虫", kind="loop", seed=4600123, seconds=46.0,
         recipe_id="insect.v1",
         recipe="Exact-period summer chorus: two pulsing narrow-band cricket carriers, katydid-like narrow noise pulse groups and slowly breathing cicada-like high shimmer."),
    dict(id="frog", name="蛙鸣", kind="events", seed=4600124,
         seconds=(0.62, 0.90, 1.32), recipe_id="frog.v1",
         recipe="Frog croaks from low harmonic saw-like sources through formant peaks, pulsed amplitude roughness, pitch contours and breath noise."),
    dict(id="lake", name="湖水", kind="loop", seed=4600125, seconds=54.0,
         recipe_id="lake.v1",
         recipe="Quiet low water bed, scattered small wrapped wavelet swishes and sparse short rising 'plip' bubbles; no large surf crests."),
    dict(id="snow", name="落雪", kind="loop", seed=4600126, seconds=54.0,
         recipe_id="snow.v1",
         recipe="Very soft airy hush: independent slowly drifting high and mid air bands, faint low air, fine micro-flutter and sparse blurred soft puffs."),
    dict(id="pine", name="松林风", kind="loop", seed=4600127, seconds=50.0,
         recipe_id="pine.v1",
         recipe="Pine-needle wind: low wind body, dense fine needle hiss with micro-texture, scattered tiny needle-touch grains and a slowly moving narrow soughing bank near 0.8 kHz."),
    dict(id="blizzard", name="风雪", kind="loop", seed=4600128, seconds=56.0,
         recipe_id="blizzard.v1",
         recipe="Strong storm wind: low rumble, roaring mid bands, two moving narrow howl banks, hissing spindrift, granular snow grains and deep irregular gusts."),
]

SPEC_BY_ID = {s["id"]: s for s in SPECS}

RUNTIME_PROCEDURAL = [
    dict(id="white", name="白噪声",
         note="Procedural at runtime; intentionally no file in sources/."),
    dict(id="pink", name="粉噪声",
         note="Procedural at runtime; intentionally no file in sources/."),
    dict(id="brown", name="棕噪声",
         note="Procedural at runtime; intentionally no file in sources/."),
]

EVENT_DURATION_GUIDE = {
    "thunder": (4.0, 8.0), "gull": (0.6, 1.5), "bird": (0.5, 1.8),
    "crackle": (0.15, 0.9), "page": (0.4, 1.2), "cup": (0.25, 0.9),
    "keys": (0.25, 1.0), "tunnel": (4.0, 8.0), "frog": (0.4, 1.4),
}


# ---------------------------------------------------------------------------
# Basic signal helpers
# ---------------------------------------------------------------------------

def _samples(seconds: float) -> int:
    return int(round(float(seconds) * SR))


def _time(n: int) -> np.ndarray:
    return np.arange(n, dtype=np.float64) / SR


def _dbamp(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def _dbfs(value: float) -> float:
    return float(20.0 * math.log10(max(float(value), 1e-15)))


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.asarray(x, dtype=np.float64) ** 2)))


def _unit(x: np.ndarray) -> np.ndarray:
    """Remove the mean and scale to unit RMS; never returns a silent layer."""
    x = np.asarray(x, dtype=np.float64)
    x = x - x.mean()
    r = _rms(x)
    if not np.isfinite(r) or r < 1e-13:
        raise ValueError("silent synthesis layer")
    return x / r


def _band_gain(f: np.ndarray, lo: float | None, hi: float | None,
               order: float = 2.0, slope: float = 0.0,
               ref: float = 1000.0) -> np.ndarray:
    """Butterworth-magnitude band shape with an optional dB/octavo tilt."""
    f = np.asarray(f, dtype=np.float64)
    g = np.zeros_like(f)
    pos = f > 0.0
    fp = f[pos]
    mag = np.ones_like(fp)
    if lo:
        mag /= np.sqrt(1.0 + (float(lo) / fp) ** (2.0 * order))
    if hi:
        mag /= np.sqrt(1.0 + (fp / float(hi)) ** (2.0 * order))
    if slope:
        mag *= 10.0 ** (float(slope) * np.log2(np.maximum(fp, 20.0) / ref) / 20.0)
    g[pos] = mag
    return g


def _fft_apply(x: np.ndarray, gain: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """Apply a zero-phase real frequency response (periodic for loop lengths)."""
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, d=1.0 / SR)
    spec = spec * gain(f)
    spec[0] = 0.0
    return np.fft.irfft(spec, n=n)


def _band_noise(rng: np.random.Generator, n: int, lo: float | None, hi: float | None,
                order: float = 2.0, slope: float = 0.0) -> np.ndarray:
    """Unit-RMS zero-phase band-shaped Gaussian noise."""
    w = rng.standard_normal(n)
    sh = _fft_apply(w, lambda f: _band_gain(f, lo, hi, order, slope))
    return _unit(sh)


def _smooth_noise(rng: np.random.Generator, n: int, cutoff_hz: float,
                  order: float = 1.0) -> np.ndarray:
    """Zero-mean, unit-RMS *periodic* smooth noise (DC forced to zero)."""
    w = rng.standard_normal(n)
    sh = _fft_apply(w, lambda f: 1.0 / np.sqrt(1.0 + (f / cutoff_hz) ** (2.0 * order)))
    return _unit(sh)


def _lognormal_envelope(rng: np.random.Generator, n: int, cutoff_hz: float,
                        depth: float, order: float = 1.0) -> np.ndarray:
    z = _smooth_noise(rng, n, cutoff_hz, order)
    env = np.exp(depth * z - 0.5 * depth * depth)
    return env / env.mean()


def _fade_window(n: int, fade_in_s: float, fade_out_s: float) -> np.ndarray:
    w = np.ones(n, dtype=np.float64)
    a = min(n // 2, max(0, int(round(fade_in_s * SR))))
    b = min(n // 2, max(0, int(round(fade_out_s * SR))))
    if a:
        w[:a] *= np.sin(0.5 * np.pi * np.linspace(0.0, 1.0, a, endpoint=False)) ** 2
    if b:
        w[n - b:] *= np.cos(0.5 * np.pi * np.linspace(0.0, 1.0, b)) ** 2
    return w


def _fade_edges(x: np.ndarray, fade_in_s: float, fade_out_s: float) -> np.ndarray:
    y = np.asarray(x, dtype=np.float64).copy()
    return y * _fade_window(y.size, fade_in_s, fade_out_s)


def _smooth_1d(arr: np.ndarray, width_s: float) -> np.ndarray:
    """Hann smoothing with edge padding (used for local curves)."""
    m = max(1, int(round(width_s * SR)))
    k = np.hanning(2 * m + 1)
    k /= k.sum()
    padded = np.pad(np.asarray(arr, dtype=np.float64), (m, m), mode="edge")
    return np.convolve(padded, k, mode="valid")


def _curve(t: np.ndarray, points: Sequence[tuple[float, float]]) -> np.ndarray:
    return np.interp(t, [p[0] for p in points], [p[1] for p in points])


def _log_freq_curve(t: np.ndarray, points: Sequence[tuple[float, float]],
                    smooth_s: float = 0.0) -> np.ndarray:
    arr = np.exp(np.interp(t, [p[0] for p in points],
                           [math.log(p[1]) for p in points]))
    if smooth_s > 0.0:
        arr = _smooth_1d(arr, smooth_s)
    return arr


def _asym_bump_local(t: np.ndarray, center: float, left: float, right: float) -> np.ndarray:
    d = t - center
    w = np.where(d < 0.0, left, right)
    return np.exp(-0.5 * (d / w) ** 2)


def _asym_bump_periodic(t: np.ndarray, center: float, left: float, right: float,
                        period: float) -> np.ndarray:
    d = (t - center + 0.5 * period) % period - 0.5 * period
    w = np.where(d < 0.0, left, right)
    return np.exp(-0.5 * (d / w) ** 2)


def _place_wrap(out: np.ndarray, start: int, sig: np.ndarray, gain: float = 1.0) -> None:
    """Add a short snippet into a circular buffer (sample indices wrap)."""
    n = out.size
    L = sig.size
    if L > n:
        raise ValueError("snippet longer than circular buffer")
    start = int(start) % n
    if start + L <= n:
        out[start:start + L] += sig * gain
    else:
        k = n - start
        out[start:] += sig[:k] * gain
        out[:L - k] += sig[k:] * gain


def _place_linear(out: np.ndarray, start: int, sig: np.ndarray, gain: float = 1.0) -> None:
    """Add a snippet to a one-shot buffer, clipping anything beyond its ends."""
    if start >= out.size:
        return
    if start < 0:
        sig = sig[-start:]
        start = 0
    L = min(sig.size, out.size - start)
    if L > 0:
        out[start:start + L] += sig[:L] * gain


def _poisson_times(rng: np.random.Generator, duration: float, rate: float) -> np.ndarray:
    times: list[float] = []
    tt = float(rng.uniform(0.0, 1.0 / rate))
    while tt < duration:
        times.append(tt)
        tt += float(rng.exponential(1.0 / rate))
    return np.asarray(times, dtype=np.float64)


def _circular_convolve(x: np.ndarray, ir: np.ndarray) -> np.ndarray:
    n = x.size
    return np.fft.irfft(np.fft.rfft(x) * np.fft.rfft(ir, n=n), n=n)


def _circular_ir(rng: np.random.Generator, rt60: float, predelay: float,
                 lo: float, hi: float) -> np.ndarray:
    """Decaying diffuse circular-convolution response, unit energy."""
    L = max(64, int(round(rt60 * 1.4 * SR)))
    zt = np.arange(L) / SR
    tail = _band_noise(rng, L, lo, hi, order=1.5, slope=-1.0)
    tau = rt60 / math.log(1000.0)
    tail *= np.exp(-zt / tau)
    pre = int(round(predelay * SR))
    ir = np.zeros(L, dtype=np.float64)
    ir[pre:] = tail[:L - pre]
    energy = float(np.sum(ir * ir))
    return ir / math.sqrt(max(energy, 1e-20))


def _gust_envelope(rng: np.random.Generator, n: int, mean_gap_s: float, base: float,
                   left: tuple[float, float], right: tuple[float, float],
                   amp: tuple[float, float], micro_depth: float = 0.0,
                   micro_cutoff_hz: float = 0.5) -> np.ndarray:
    """Mean-1 circular gust envelope from wrapped asymmetric Gaussian lobes."""
    T = n / SR
    t = _time(n)
    count = max(1, int(round(T / mean_gap_s)))
    gaps = rng.uniform(0.65, 1.35, count)
    gaps *= T / gaps.sum()
    centers = np.cumsum(gaps) - gaps[0] + float(rng.uniform(0.0, T))
    centers %= T
    env = np.full(n, base, dtype=np.float64)
    for c in centers:
        env += float(rng.uniform(*amp)) * _asym_bump_periodic(
            t, float(c), float(rng.uniform(*left)), float(rng.uniform(*right)), T)
    if micro_depth:
        env *= np.exp(micro_depth * _smooth_noise(rng, n, micro_cutoff_hz, 1.0))
    env /= env.mean()
    return env


def _moving_formant_noise(rng: np.random.Generator, n: int, log2_center: np.ndarray,
                          centers: np.ndarray, width_oct: float = 0.25,
                          band_halfwidth_oct: float = 0.20) -> np.ndarray:
    """Crossfaded narrow-band noises approximating a moving noise formant."""
    out = np.zeros(n, dtype=np.float64)
    for c in centers:
        band = _band_noise(rng, n, float(c) * 2.0 ** (-band_halfwidth_oct),
                           float(c) * 2.0 ** band_halfwidth_oct, order=2.0)
        w = np.exp(-0.5 * ((np.log2(float(c)) - log2_center) / width_oct) ** 2)
        out += band * w
    return _unit(out)


def _damped_noise(rng: np.random.Generator, lo: float, hi: float, tau: float,
                  order: float = 1.5) -> np.ndarray:
    """Band-limited damped noise burst, peak-normalized to 1 (0.15..6 tau)."""
    L = max(16, int(round(tau * SR * 6.5)))
    tt = np.arange(L) / SR
    sig = _band_noise(rng, L, lo, hi, order=order) * np.exp(-tt / tau)
    peak = float(np.max(np.abs(sig)))
    return sig / max(peak, 1e-15)


def _damped_tone(t: np.ndarray, freq: float, tau: float, amp: float = 1.0,
                 phase: float = 0.0) -> np.ndarray:
    return amp * np.sin(TAU * freq * t + phase) * np.exp(-t / tau)


def _grain_kernel(rng: np.random.Generator, dur: float, lo: float, hi: float,
                  order: float = 1.5) -> np.ndarray:
    """Peak-normalized short band-noise grain with a compact smooth window."""
    L = max(24, int(round(dur * SR)))
    u = np.arange(L) / max(1, L - 1)
    carrier = _band_noise(rng, L, lo, hi, order=order)
    env = np.sin(np.pi * u) ** 0.8 * np.exp(-1.2 * u)
    sig = carrier * env
    return sig / max(float(np.max(np.abs(sig))), 1e-15)


# ---------------------------------------------------------------------------
# Level calibration
# ---------------------------------------------------------------------------

def _level_loop(x: np.ndarray, target_dbfs: float, ceiling_dbfs: float = -4.0) -> np.ndarray:
    """Set RMS while keeping the peak under the pre-encode ceiling.

    Most dense/noisy loops already fit.  If peaky material would exceed the
    ceiling, a memoryless tanh peak compressor is applied with the smallest
    drive that reaches the requested RMS/peak ratio.  Circularity is preserved
    by every memoryless or frequency-domain operation used here.
    """
    u = _unit(x)
    T = _dbamp(target_dbfs)
    C = _dbamp(ceiling_dbfs)
    direct = u * T
    if float(np.max(np.abs(direct))) <= C:
        return direct
    need = C / T

    def ratio(g: float) -> float:
        z = np.tanh(g * u)
        return float(np.max(np.abs(z)) / _rms(z))

    lo, hi = 0.0, 1.0
    while ratio(hi) > need:
        hi *= 2.0
        if hi > 65536.0:
            raise ValueError("cannot peak-limit loop")
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        if ratio(mid) > need:
            lo = mid
        else:
            hi = mid
    z = np.tanh(hi * u)
    z *= T / _rms(z)
    p = float(np.max(np.abs(z)))
    if p > C:
        z *= C / p
    return z


def _level_event(x: np.ndarray, rms_target_dbfs: float = EVENT_RMS_TARGET_DB,
                 ceiling_dbfs: float = EVENT_PEAK_CEILING_DB,
                 fade_in_s: float = 0.004, fade_out_s: float = 0.012) -> np.ndarray:
    """Remove DC, calibrate to RMS, peak-cap by scaling, and zero the edges."""
    y = np.asarray(x, dtype=np.float64).copy()
    y -= y.mean()
    r = _rms(y)
    if r < 1e-13:
        raise ValueError("silent event")
    y *= _dbamp(rms_target_dbfs) / r
    peak = float(np.max(np.abs(y)))
    ceiling = _dbamp(ceiling_dbfs)
    if peak > ceiling:
        y *= ceiling / peak
    return y * _fade_window(y.size, fade_in_s, fade_out_s)


# ---------------------------------------------------------------------------
# OGG writing, page serial normalization and measurement
# ---------------------------------------------------------------------------

def _make_crc_table() -> list[int]:
    table: list[int] = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            if r & 0x80000000:
                r = ((r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                r = (r << 1) & 0xFFFFFFFF
        table.append(r)
    return table


_OGG_CRC_TABLE = _make_crc_table()


def _ogg_crc(page: bytes) -> int:
    crc = 0
    table = _OGG_CRC_TABLE
    for byte in page:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ table[((crc >> 24) & 0xFF) ^ byte]
    return crc


def _normalize_ogg_serial(path: Path, key: str) -> None:
    """Make a single-stream libsndfile OGG byte-stable across runs.

    libsndfile chooses a random Ogg bitstream serial.  Replace it (and all
    page CRCs) deterministically.  Compressed packets and granule positions
    are not touched.
    """
    data = bytearray(path.read_bytes())
    digest = hashlib.sha256(("merodita-ambient-460:" + key).encode("utf-8")).digest()
    base_serial = int.from_bytes(digest[:4], "little") or 1
    streams: dict[int, int] = {}
    off = 0
    pages = 0
    while off < len(data):
        if data[off:off + 4] != b"OggS":
            raise ValueError(f"bad Ogg capture pattern at {off} in {path}")
        nseg = data[off + 26]
        if off + 27 + nseg > len(data):
            raise ValueError(f"truncated Ogg segment table in {path}")
        segs = data[off + 27:off + 27 + nseg]
        size = 27 + nseg + sum(segs)
        if off + size > len(data):
            raise ValueError(f"truncated Ogg page in {path}")
        page = bytearray(data[off:off + size])
        old_serial = struct.unpack_from("<I", page, 14)[0]
        if old_serial not in streams:
            if len(streams) >= 1:
                raise ValueError(f"unexpected multiplexed Ogg stream in {path}")
            streams[old_serial] = 0
        serial = (base_serial + streams[old_serial]) & 0xFFFFFFFF or 1
        struct.pack_into("<I", page, 14, serial)
        struct.pack_into("<I", page, 22, 0)
        struct.pack_into("<I", page, 22, _ogg_crc(bytes(page)))
        data[off:off + size] = page
        off += size
        pages += 1
    if off != len(data) or pages == 0:
        raise ValueError(f"malformed Ogg file {path}")
    path.write_bytes(data)


def _write_ogg(path: Path, x: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.ascontiguousarray(np.asarray(x, dtype=np.float32))
    if pcm.ndim != 1 or not np.all(np.isfinite(pcm)):
        raise ValueError(f"invalid PCM for {path}")
    if float(np.max(np.abs(pcm))) >= 1.0:
        raise ValueError(f"PCM would clip before encoding: {path}")
    # A single huge write can exhaust libsndfile's Vorbis path; chunked writes
    # are equivalent for the codec and also let long loops stay memory-light.
    with sf.SoundFile(str(path), mode="w", samplerate=SR, channels=1,
                      format="OGG", subtype="VORBIS",
                      compression_level=COMPRESSION_LEVEL) as handle:
        for i in range(0, pcm.size, OGG_CHUNK):
            handle.write(pcm[i:i + OGG_CHUNK])
    _normalize_ogg_serial(path, path.relative_to(AMBIENT_DIR).as_posix())


def _analyze_file(path: Path, kind: str) -> dict:
    info = sf.info(str(path))
    y, sr = sf.read(str(path), dtype="float64", always_2d=False)
    if sr != SR or y.ndim != 1:
        raise ValueError(f"unexpected decoded layout for {path}")
    rms = _rms(y)
    peak = float(np.max(np.abs(y)))
    entry = {
        "path": path.relative_to(AMBIENT_DIR).as_posix(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "container": "OGG",
        "codec": "Vorbis",
        "sample_rate": int(sr),
        "channels": 1,
        "frames": int(y.size),
        "duration_s": round(y.size / SR, 6),
        "rms_dbfs": round(_dbfs(rms), 4),
        "peak_dbfs": round(_dbfs(peak), 4),
        "dc_offset": round(float(np.mean(y)), 8),
        "finite": bool(np.all(np.isfinite(y))),
        "bytes": int(path.stat().st_size),
    }
    if kind == "loop":
        d = np.diff(np.r_[y, y[:1]])
        adj_rms = _rms(d)
        seam = float(abs(y[0] - y[-1]))
        # Neighbouring differences within 64 samples of each side of the seam.
        local = np.r_[np.diff(y[-65:]), np.diff(y[:65])]
        local_rms = _rms(local)
        entry.update({
            "seam_jump": round(seam, 8),
            "adjacent_diff_rms": round(adj_rms, 8),
            "seam_jump_over_adjacent_rms": round(seam / max(adj_rms, 1e-15), 5),
            "local_adjacent_diff_rms": round(local_rms, 8),
        })
    return entry


# ---------------------------------------------------------------------------
# Continuous loops (circular synthesis; no fade/crossfade at the loop seam)
# ---------------------------------------------------------------------------

def synth_rain(rng: np.random.Generator, seconds: float) -> np.ndarray:
    n = _samples(seconds)
    env = _lognormal_envelope(rng, n, 0.11, 0.10)
    fine = _band_noise(rng, n, 850, 9500, order=2.0, slope=-1.3)
    low = _band_noise(rng, n, 130, 900, order=2.0, slope=-2.5)
    wash = _unit(fine + 0.35 * low) * env

    high_drops = np.zeros(n)
    for _ in range(int(round(seconds * 310))):
        tau = float(rng.uniform(0.00055, 0.0032))
        freq = float(np.exp(rng.uniform(math.log(2400.0), math.log(8600.0))))
        L = int(math.ceil(tau * SR * 5.5)) + 1
        tt = np.arange(L) / SR
        sig = np.sin(TAU * freq * tt) * np.exp(-tt / tau)
        gain = float(np.exp(rng.normal(0.0, 0.42)))
        _place_wrap(high_drops, int(rng.integers(0, n)), sig, gain)

    mid_drops = np.zeros(n)
    for _ in range(int(round(seconds * 42))):
        tau = float(rng.uniform(0.003, 0.014))
        freq = float(np.exp(rng.uniform(math.log(420.0), math.log(2100.0))))
        L = int(math.ceil(tau * SR * 5.5)) + 1
        tt = np.arange(L) / SR
        sig = np.sin(TAU * freq * tt) * np.exp(-tt / tau)
        gain = float(np.exp(rng.normal(0.0, 0.40)))
        _place_wrap(mid_drops, int(rng.integers(0, n)), sig, gain)

    # The drops are deliberately high-pass/dense: this is a wash of fine rain,
    # not a sparse pane tap pattern.
    mix = _unit(wash) + 0.353 * _unit(high_drops) + 0.26 * _unit(mid_drops)
    return _level_loop(mix, -20.2)


def _glass_tap(rng: np.random.Generator, base: float, duration: float = 0.34) -> np.ndarray:
    n = _samples(duration)
    t = _time(n)
    y = np.zeros(n)
    # Damped modes of a small pane/droplet contact.  The low ratio is the
    # panel/water thunk; the upper ratios are deliberately inharmonic.
    modes = [
        (0.42, 0.34, 0.030), (1.00, 1.00, 0.058), (1.58, 0.62, 0.040),
        (2.09, 0.46, 0.027), (2.72, 0.31, 0.019), (3.37, 0.21, 0.014),
        (4.16, 0.13, 0.010), (5.04, 0.08, 0.007),
    ]
    for ratio, amp, tau in modes:
        freq = base * ratio * float(rng.uniform(0.985, 1.015))
        if freq >= 0.45 * SR:
            continue
        a = amp * float(rng.uniform(0.75, 1.25))
        d = tau * float(rng.uniform(0.82, 1.24))
        y += a * np.sin(TAU * freq * t) * np.exp(-t / d)
    nk = min(n, _samples(0.014))
    tk = np.arange(nk) / SR
    click = _band_noise(rng, nk, 1800, 11000, order=1.5)
    click *= np.exp(-tk / float(rng.uniform(0.0007, 0.0020)))
    y[:nk] += click * float(rng.uniform(0.55, 1.0)) * 1.8
    nm = min(n, _samples(0.035))
    tm = np.arange(nm) / SR
    knock = _band_noise(rng, nm, 450, 2600, order=1.5)
    knock *= np.exp(-tm / float(rng.uniform(0.005, 0.012)))
    y[:nm] += knock * float(rng.uniform(0.20, 0.40))
    y -= y.mean()
    return y / max(float(np.max(np.abs(y))), 1e-15)


def synth_glass(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    # Quiter wet atmosphere around the taps; this should read as rain on glass.
    fine = _band_noise(rng, n, 480, 5800, order=2.0, slope=-2.2)
    low = _band_noise(rng, n, 120, 720, order=2.0, slope=-2.7)
    base_env = _lognormal_envelope(rng, n, 0.12, 0.11)
    wash = _unit(fine + 0.28 * low) * base_env

    hits = np.zeros(n)
    rate = 3.2
    for tt in _poisson_times(rng, T, rate):
        strength = float(np.exp(rng.normal(0.0, 0.42)))
        if rng.random() < 0.20:
            strength *= 0.28  # soft wet touch
        strength = min(strength, 2.6)
        base = float(rng.uniform(760.0, 1060.0))
        hit = _glass_tap(rng, base, duration=float(rng.uniform(0.30, 0.38)))
        _place_wrap(hits, int(round(tt * SR)), hit, strength)

    # Sparse pane hits have a much larger peak factor than the rain bed.  Keep
    # them as prominent peaks, but do not let them swamp loop RMS (otherwise
    # satisfying the RMS and peak contract would require audible peak limiting).
    mix = 0.48 * _unit(wash) + 0.096 * _unit(hits)
    return _level_loop(mix, -20.8)


def synth_city(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)

    rum = _band_noise(rng, n, 28, 220, order=2.0, slope=-2.5)
    rum *= _lognormal_envelope(rng, n, 0.22, 0.10)
    wash = _band_noise(rng, n, 180, 1500, order=2.0, slope=-3.2)
    wash *= _lognormal_envelope(rng, n, 0.17, 0.16)
    air = _band_noise(rng, n, 1200, 4500, order=2.0, slope=-4.5)
    air *= _lognormal_envelope(rng, n, 0.12, 0.12)

    passes = np.zeros(n)
    count = max(1, int(round(T / 7.7)))
    gap = T / count
    start0 = float(rng.uniform(0.0, gap))
    centers = (start0 + np.arange(count) * gap + rng.uniform(-0.26 * gap, 0.26 * gap, count)) % T
    for c in centers:
        dur = float(rng.uniform(4.0, 5.8))
        m = _samples(dur)
        lt = _time(m)
        peak_pos = dur * float(rng.uniform(0.32, 0.45))
        env = _asym_bump_local(lt, peak_pos, float(rng.uniform(0.8, 1.25)),
                               float(rng.uniform(1.2, 2.0)))
        env *= _fade_window(m, 0.25, 0.4)
        swish = _band_noise(rng, m, 180, 1450, order=2.0, slope=-3.0)
        low_swish = _band_noise(rng, m, 55, 260, order=2.0, slope=-2.8)
        hiss = _band_noise(rng, m, 1700, 5000, order=2.0, slope=-4.5)
        sig = (swish + 0.40 * low_swish + 0.22 * hiss) * env
        _place_wrap(passes, int(round(((c - peak_pos) % T) * SR)), sig,
                    float(np.exp(rng.normal(0.0, 0.22))))

    mix = (_unit(rum) + 0.55 * _unit(wash) + 0.15 * _unit(air)
           + 0.72 * _unit(passes))
    # t is intentionally unused by name; keep the local time grid for symmetry.
    del t
    return _level_loop(mix, -20.0)


def synth_wave(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    count = 7
    gap = T / count
    start0 = float(rng.uniform(0.0, gap))

    low_env = np.full(n, 0.075)
    mid_env = np.full(n, 0.055)
    foam_env = np.full(n, 0.032)
    break_env = np.full(n, 0.012)
    for i in range(count):
        c = (start0 + i * gap + float(rng.uniform(-0.70, 0.70))) % T
        amp = float(rng.uniform(0.72, 1.05))
        left = float(rng.uniform(1.9, 2.7))
        right = float(rng.uniform(2.6, 3.8))
        low_env += 0.82 * amp * _asym_bump_periodic(t, c - 0.25, left * 1.15, right * 1.35, T)
        mid_env += 0.90 * amp * _asym_bump_periodic(t, c, left * 0.80, right * 0.90, T)
        break_env += 0.80 * amp * _asym_bump_periodic(t, c + 0.38, left * 0.30, right * 0.38, T)
        foam_env += amp * _asym_bump_periodic(t, c + 0.75, left * 0.52, right * 1.05, T)

    low = _band_noise(rng, n, 30, 180, order=3.0, slope=-3.0) * low_env
    mid = _band_noise(rng, n, 140, 1200, order=2.0, slope=-2.5) * mid_env
    wash = _band_noise(rng, n, 500, 2600, order=2.0, slope=-3.0) * (mid_env ** 1.25)
    texture = np.exp(0.14 * _smooth_noise(rng, n, 28.0, 1.0))
    foam = _band_noise(rng, n, 1800, 9000, order=2.0, slope=-1.7) * foam_env * texture
    breaking = _band_noise(rng, n, 900, 6000, order=2.0, slope=-2.0) * break_env

    mix = (0.90 * _unit(low) + 1.00 * _unit(mid) + 0.38 * _unit(wash)
           + 0.78 * _unit(foam) + 0.25 * _unit(breaking))
    return _level_loop(mix, -19.3)


def synth_wind(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    env = _gust_envelope(rng, n, mean_gap_s=5.6, base=0.22,
                         left=(1.3, 2.4), right=(1.8, 3.2), amp=(0.55, 1.05),
                         micro_depth=0.10, micro_cutoff_hz=0.8)
    micro = np.exp(0.07 * _smooth_noise(rng, n, 18.0, 1.0))
    low = _band_noise(rng, n, 55, 320, order=2.0, slope=-3.5) * (env ** 1.10)
    mid = _band_noise(rng, n, 260, 1200, order=2.0, slope=-3.0) * (env ** 0.95) * micro
    high = _band_noise(rng, n, 1000, 5200, order=2.0, slope=-3.5) * (env ** 1.25) * micro

    phase_a, phase_b = rng.uniform(0.0, TAU, 2)
    log2_center = (math.log2(680.0)
                   + 0.20 * np.sin(TAU * 2.0 * t / T + phase_a)
                   + 0.10 * np.sin(TAU * 5.0 * t / T + phase_b)
                   + 0.05 * np.sin(TAU * 3.0 * t / T + 0.4))
    sough = _moving_formant_noise(rng, n, log2_center, np.geomspace(380.0, 1300.0, 7),
                                  width_oct=0.22, band_halfwidth_oct=0.20)
    sough *= env ** 1.4

    mix = (_unit(low) * 0.55 + _unit(mid) * 1.00
           + _unit(high) * 0.45 + _unit(sough) * 0.45)
    return _level_loop(mix, -20.2)


def synth_sand(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    count = 6
    gap = T / count
    start0 = float(rng.uniform(0.0, gap))
    body_env = np.full(n, 0.16)
    fizz_env = np.full(n, 0.035)
    for i in range(count):
        c = (start0 + i * gap + float(rng.uniform(-0.85, 0.85))) % T
        amp = float(rng.uniform(0.72, 1.05))
        body_env += amp * _asym_bump_periodic(
            t, c - 0.15, float(rng.uniform(1.1, 1.6)), float(rng.uniform(1.7, 2.5)), T)
        fizz_env += 0.90 * amp * _asym_bump_periodic(
            t, c + 0.55, float(rng.uniform(0.6, 0.95)), float(rng.uniform(1.7, 2.7)), T)

    body = _band_noise(rng, n, 170, 2800, order=2.0, slope=-2.4) * body_env
    low = _band_noise(rng, n, 70, 500, order=2.0, slope=-3.0) * body_env
    micro = np.exp(0.10 * _smooth_noise(rng, n, 55.0, 1.0))
    fizz = _band_noise(rng, n, 2500, 9500, order=2.0, slope=-2.0) * fizz_env * micro

    grains = np.zeros(n)
    for _ in range(int(round(seconds * 135))):
        idx = int(rng.integers(0, n))
        tau = float(rng.uniform(0.0002, 0.0009))
        freq = float(np.exp(rng.uniform(math.log(3200.0), math.log(10000.0))))
        L = max(6, int(math.ceil(tau * SR * 5.5)) + 1)
        tt = np.arange(L) / SR
        sig = np.sin(TAU * freq * tt) * np.exp(-tt / tau)
        gain = float(np.exp(rng.normal(0.0, 0.40))) * float(fizz_env[idx] ** 0.8)
        _place_wrap(grains, idx, sig, gain)

    mix = (_unit(body) + 0.45 * _unit(low) + 0.64 * _unit(fizz)
           + 0.18 * _unit(grains))
    return _level_loop(mix, -20.8)


def _water_bubble(rng: np.random.Generator, freq: float, dur: float,
                  rise_ratio: float) -> np.ndarray:
    m = max(48, _samples(dur))
    u = np.arange(m) / max(1, m - 1)
    inst_f = freq * (1.0 + (rise_ratio - 1.0) * u)
    phase = TAU * np.cumsum(inst_f) / SR
    env = (np.sin(np.pi * u) ** 0.45) * np.exp(-1.5 * u)
    sig = np.sin(phase) * env
    return sig / max(float(np.max(np.abs(sig))), 1e-15)


def synth_stream(rng: np.random.Generator, seconds: float) -> np.ndarray:
    n = _samples(seconds)
    flow_hi = _band_noise(rng, n, 700, 7000, order=2.0, slope=-2.0)
    flow_hi *= _lognormal_envelope(rng, n, 0.09, 0.10)
    flow_hi *= np.exp(0.25 * _smooth_noise(rng, n, 9.0, 1.0))
    flow_mid = _band_noise(rng, n, 200, 1600, order=2.0, slope=-2.5)
    flow_mid *= _lognormal_envelope(rng, n, 0.13, 0.09)

    high_bubbles = np.zeros(n)
    for _ in range(int(round(seconds * 19))):
        freq = float(np.exp(rng.uniform(math.log(700.0), math.log(3400.0))))
        dur = float(rng.uniform(0.012, 0.055))
        sig = _water_bubble(rng, freq, dur, float(rng.uniform(1.10, 1.75)))
        gain = float(np.exp(rng.normal(0.0, 0.36)))
        _place_wrap(high_bubbles, int(rng.integers(0, n)), sig, gain)

    low_bubbles = np.zeros(n)
    for _ in range(int(round(seconds * 5))):
        freq = float(np.exp(rng.uniform(math.log(220.0), math.log(650.0))))
        dur = float(rng.uniform(0.06, 0.16))
        sig = _water_bubble(rng, freq, dur, float(rng.uniform(1.04, 1.30)))
        gain = float(np.exp(rng.normal(0.0, 0.34)))
        _place_wrap(low_bubbles, int(rng.integers(0, n)), sig, gain)

    mix = (_unit(flow_hi) + 0.55 * _unit(flow_mid)
           + 0.52 * _unit(high_bubbles) + 0.42 * _unit(low_bubbles))
    return _level_loop(mix, -20.3)


def synth_leaves(rng: np.random.Generator, seconds: float) -> np.ndarray:
    n = _samples(seconds)
    env = _gust_envelope(rng, n, mean_gap_s=6.2, base=0.30,
                         left=(0.8, 1.8), right=(1.2, 2.3), amp=(0.35, 0.65),
                         micro_depth=0.04, micro_cutoff_hz=1.2)
    texture = np.exp(0.07 * _smooth_noise(rng, n, 55.0, 1.0))
    rustle = _band_noise(rng, n, 1500, 8200, order=2.0, slope=-2.0)
    rustle *= (env ** 1.15) * texture

    kernels = []
    for _ in range(24):
        dur = float(np.exp(rng.uniform(math.log(0.008), math.log(0.065))))
        lo = float(rng.uniform(1600.0, 3200.0))
        hi = float(rng.uniform(5500.0, 9500.0))
        kernels.append(_grain_kernel(rng, dur, lo, hi, order=1.4))
    flutter = np.zeros(n)
    candidates = int(round(seconds * 55))
    positions = rng.integers(0, n, candidates)
    accept = rng.random(candidates) < (env / env.max())[positions]
    for pos, ok in zip(positions, accept):
        if not ok:
            continue
        k = kernels[int(rng.integers(0, len(kernels)))]
        gain = float(np.exp(rng.normal(0.0, 0.48)))
        _place_wrap(flutter, int(pos), k, gain)

    ticks = np.zeros(n)
    candidates = int(round(seconds * 9))
    positions = rng.integers(0, n, candidates)
    accept = rng.random(candidates) < (env / env.max())[positions]
    for pos, ok in zip(positions, accept):
        if not ok:
            continue
        k = _grain_kernel(rng, float(rng.uniform(0.003, 0.010)),
                          float(rng.uniform(3000.0, 4800.0)),
                          float(rng.uniform(7500.0, 10000.0)), order=1.2)
        _place_wrap(ticks, int(pos), k, float(np.exp(rng.normal(-0.2, 0.45))))

    air = _band_noise(rng, n, 180, 900, order=2.0, slope=-3.0) * (env ** 0.8)
    mix = (_unit(rustle) + 0.36 * _unit(flutter) + 0.13 * _unit(ticks)
           + 0.30 * _unit(air))
    return _level_loop(mix, -21.5)


def _bamboo_creak(rng: np.random.Generator, dur: float, pitch: float) -> np.ndarray:
    n = _samples(dur)
    u = np.arange(n) / max(1, n - 1)
    shape = [(0.0, 0.80), (0.22, 1.05), (0.45, 0.92), (0.66, 1.22),
             (0.82, 0.95), (1.0, 0.72)]
    # Add a little slip-rate irregularity before integrating frequency.
    f0 = _curve(u, [(x, y * pitch * float(rng.uniform(0.97, 1.03))) for x, y in shape])
    f0 *= 1.0 + 0.025 * np.sin(TAU * 13.0 * u * dur + float(rng.uniform(0.0, TAU)))
    f0 = _smooth_1d(f0, 0.012)
    phase = TAU * np.cumsum(f0) / SR
    y = np.zeros(n)
    k_max = max(1, min(20, int(3600.0 / float(np.max(f0)))))
    phi0 = float(rng.uniform(0.0, TAU))
    for k in range(1, k_max + 1):
        y += (1.0 / k ** 0.9) * np.sin(k * phase + 0.12 * k * phi0)
    f1 = float(rng.uniform(390.0, 520.0))
    f2 = float(rng.uniform(760.0, 1080.0))

    def wood_gain(f: np.ndarray) -> np.ndarray:
        g = _band_gain(f, 120.0, 3600.0, order=1.5, slope=-1.5)
        g *= (1.0 + 2.2 * np.exp(-0.5 * (np.log2(np.maximum(f, 1.0) / f1) / 0.22) ** 2)
              + 1.3 * np.exp(-0.5 * (np.log2(np.maximum(f, 1.0) / f2) / 0.20) ** 2))
        return g

    y = _unit(_fft_apply(y, wood_gain))
    friction = _band_noise(rng, n, 650, 3600, order=1.5, slope=-2.0)
    y += 0.09 * friction
    env = _smooth_1d(_curve(u, [(0.0, 0.0), (0.08, 0.65), (0.22, 0.92),
                               (0.42, 0.55), (0.55, 0.80), (0.70, 0.50),
                               (0.86, 0.70), (1.0, 0.0)]), 0.012)
    y *= env
    return y / max(float(np.max(np.abs(y))), 1e-15)


def _bamboo_knock(rng: np.random.Generator, base: float, dur: float = 0.28) -> np.ndarray:
    n = _samples(dur)
    t = _time(n)
    y = np.zeros(n)
    modes = [(base, 1.0, 0.075), (base * 1.72, 0.55, 0.052),
             (base * 2.62, 0.32, 0.034), (base * 3.35, 0.18, 0.022)]
    for freq, amp, tau in modes:
        f = freq * float(rng.uniform(0.98, 1.02))
        y += amp * float(rng.uniform(0.8, 1.2)) * np.sin(TAU * f * t) * np.exp(
            -t / (tau * float(rng.uniform(0.85, 1.2))))
    nlo = min(n, _samples(0.10))
    tlo = np.arange(nlo) / SR
    low = _band_noise(rng, nlo, 90, 380, order=1.5) * np.exp(-tlo / 0.024)
    y[:nlo] += 0.50 * low
    nc = min(n, _samples(0.018))
    tc = np.arange(nc) / SR
    click = _band_noise(rng, nc, 500, 4200, order=1.5) * np.exp(-tc / 0.0035)
    y[:nc] += 0.55 * click
    y -= y.mean()
    return y / max(float(np.max(np.abs(y))), 1e-15)


def synth_bamboo(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    env = _gust_envelope(rng, n, mean_gap_s=6.6, base=0.24,
                         left=(1.2, 2.3), right=(1.6, 3.0), amp=(0.45, 0.85),
                         micro_depth=0.06, micro_cutoff_hz=0.9)
    texture = np.exp(0.14 * _smooth_noise(rng, n, 48.0, 1.0))
    rustle = _band_noise(rng, n, 1300, 6500, order=2.0, slope=-2.6) * env * texture
    air = _band_noise(rng, n, 110, 750, order=2.0, slope=-3.2) * (env ** 0.9)

    creaks = np.zeros(n)
    for _ in range(6):
        dur = float(rng.uniform(0.55, 1.15))
        sig = _bamboo_creak(rng, dur, float(rng.uniform(72.0, 118.0)))
        _place_wrap(creaks, int(rng.uniform(0.0, T) * SR), sig,
                    float(rng.uniform(0.55, 1.0)))

    knocks = np.zeros(n)
    for k in range(9):
        start = float(rng.uniform(0.0, T))
        base = float(rng.uniform(330.0, 660.0))
        sig = _bamboo_knock(rng, base, float(rng.uniform(0.22, 0.32)))
        gain = float(rng.uniform(0.42, 0.95))
        _place_wrap(knocks, int(start * SR), sig, gain)
        if k % 3 == 0:
            sig2 = _bamboo_knock(rng, base * float(rng.uniform(0.90, 1.04)), 0.24)
            _place_wrap(knocks, int(((start + float(rng.uniform(0.09, 0.17))) % T) * SR),
                        sig2, gain * 0.36)

    mix = (_unit(rustle) + 0.32 * _unit(air) + 0.158 * _unit(creaks)
           + 0.136 * _unit(knocks))
    return _level_loop(mix, -21.4)


def synth_fire(rng: np.random.Generator, seconds: float) -> np.ndarray:
    n = _samples(seconds)
    slow = _lognormal_envelope(rng, n, 0.20, 0.16)
    flutter = _lognormal_envelope(rng, n, 3.8, 0.20)
    flutter_fast = _lognormal_envelope(rng, n, 15.0, 0.10)
    roar = _band_noise(rng, n, 32, 420, order=2.2, slope=-2.5)
    roar *= (slow ** 0.8) * (flutter ** 0.6)
    flame = _band_noise(rng, n, 260, 1800, order=2.0, slope=-3.0)
    flame *= flutter * flutter_fast
    hiss = _band_noise(rng, n, 1800, 7000, order=2.0, slope=-3.5)
    hiss *= flutter_fast * (slow ** 0.4)

    embers = np.zeros(n)
    for _ in range(130):
        k = _grain_kernel(rng, float(rng.uniform(0.004, 0.025)),
                          float(rng.uniform(2800.0, 4500.0)),
                          float(rng.uniform(6000.0, 8000.0)), order=1.4)
        _place_wrap(embers, int(rng.integers(0, n)), k, float(np.exp(rng.normal(0.0, 0.5))))

    mix = (_unit(roar) + 0.55 * _unit(flame) + 0.20 * _unit(hiss)
           + 0.075 * _unit(embers))
    return _level_loop(mix, -19.9)


def synth_room(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    slow = _lognormal_envelope(rng, n, 0.09, 0.025)
    low = _band_noise(rng, n, 28, 260, order=2.0, slope=-2.5) * slow
    mid = _band_noise(rng, n, 180, 900, order=2.0, slope=-3.5) * slow
    air = _band_noise(rng, n, 900, 5200, order=2.0, slope=-4.0) * slow
    hum = np.zeros(n)
    for freq, amp, phase in [(50, 1.0, 0.12), (100, 0.36, 1.1), (150, 0.16, 2.3),
                             (200, 0.08, 0.4), (250, 0.05, 1.7)]:
        hum += amp * np.sin(TAU * freq * t + phase)
    hum = _unit(hum)
    # A whisper of moving-air narrow noise keeps the hum from sounding like a
    # test tone while the overall room tone remains essentially steady.
    whisper = _band_noise(rng, n, 280, 620, order=2.0, slope=-2.0)
    mix = (_unit(low) + 0.34 * _unit(mid) + 0.115 * _unit(air)
           + 0.10 * _unit(hum) + 0.045 * _unit(whisper))
    return _level_loop(mix, -21.2)


_VOWEL_FORMANTS = (
    (730.0, 1090.0, 2440.0, 3400.0),  # a
    (530.0, 1840.0, 2480.0, 3500.0),  # e
    (270.0, 2290.0, 3010.0, 3700.0),  # i
    (570.0, 840.0, 2410.0, 3300.0),   # o
    (300.0, 870.0, 2240.0, 3300.0),   # u
    (660.0, 1720.0, 2410.0, 3500.0),  # ae
    (500.0, 1500.0, 2500.0, 3500.0),  # schwa
    (490.0, 1350.0, 1690.0, 3300.0),  # er
)


def _babble_syllable(rng: np.random.Generator, f0_start: float, f0_end: float,
                     formants: Sequence[float], dur: float, scale: float,
                     amp: float) -> np.ndarray:
    """One language-free CV-like vowel syllable: buzz source + 4 formants."""
    n = max(96, _samples(dur))
    u = np.arange(n) / max(1, n - 1)
    f0 = f0_start * (f0_end / f0_start) ** u
    phase = TAU * np.cumsum(f0) / SR
    k_max = max(4, min(52, int(4300.0 / float(np.max(f0)))))
    src = np.zeros(n)
    for k in range(1, k_max + 1):
        src += (1.0 / k ** 0.88) * np.sin(k * phase)
    aspiration = _band_noise(rng, n, 800, 4800, order=1.5, slope=-2.0)
    src += 0.07 * aspiration * _rms(src)
    voiced = np.zeros(n)
    weights = (1.0, 0.58, 0.30, 0.11)
    bandwidths = (80.0, 110.0, 155.0, 220.0)
    for ff, w, bw in zip(formants, weights, bandwidths):
        f = ff * scale
        q = f / (bw * scale)
        b, a = signal.iirpeak(f, q, fs=SR)
        voiced += w * signal.lfilter(b, a, src)
    voiced = _unit(voiced) * amp
    env = _smooth_1d(_curve(u, [(0.0, 0.0), (0.10, 0.75), (0.28, 1.0),
                                (0.68, 0.85), (0.90, 0.35), (1.0, 0.0)]), 0.012)
    return voiced * env


def synth_cafe(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    voices = np.zeros(n)
    # Twelve overlapping voice streams.  There is no lexical model, text,
    # phoneme sequence or language: only randomized vowel qualities and simple
    # vowel-like pitch contours, which is what keeps the murmur non-linguistic.
    for v in range(12):
        if v < 6:
            f0 = float(rng.uniform(95.0, 145.0))
            fscale = float(rng.uniform(0.86, 1.0))
            vg = float(rng.uniform(0.65, 1.0))
            n_phr = int(rng.integers(14, 20))
        else:
            f0 = float(rng.uniform(165.0, 225.0))
            fscale = float(rng.uniform(1.04, 1.15))
            vg = float(rng.uniform(0.50, 0.85))
            n_phr = int(rng.integers(16, 23))
        for phr in range(n_phr):
            start = (phr + float(rng.uniform(0.03, 0.85))) / n_phr * T
            cursor = start
            nsyll = int(rng.integers(2, 6))
            decl = float(rng.uniform(-0.10, -0.01))
            for j in range(nsyll):
                last = j == nsyll - 1
                dur = float(rng.uniform(0.13, 0.28)) * (1.25 if last else 1.0)
                dur = min(dur, 0.40)
                formants = _VOWEL_FORMANTS[int(rng.integers(0, len(_VOWEL_FORMANTS)))]
                base_pitch = f0 * (1.0 + decl * j / max(1, nsyll - 1))
                f_start = base_pitch * float(rng.uniform(0.96, 1.05))
                f_end = f_start * float(rng.uniform(0.94, 1.03))
                amp = float(np.exp(rng.normal(0.0, 0.20))) * (1.10 if last else 1.0)
                syl = _babble_syllable(rng, f_start, f_end, formants, dur, fscale, amp)
                _place_wrap(voices, int(round(cursor * SR)), syl, vg)
                cursor += dur + float(rng.uniform(0.015, 0.065))

    voices = _fft_apply(voices, lambda f: _band_gain(f, 90.0, 4200.0, order=2.0, slope=-2.5))
    dry = _unit(voices)
    ir = _circular_ir(rng, rt60=0.48, predelay=0.022, lo=180.0, hi=3800.0)
    wet = _unit(_circular_convolve(dry, ir))
    bed = _band_noise(rng, n, 100, 3800, order=2.0, slope=-3.2)
    bed *= _lognormal_envelope(rng, n, 0.35, 0.17)
    mix = dry + 0.72 * wet + 0.16 * _unit(bed)
    return _level_loop(mix, -20.8)


def _rail_clack(rng: np.random.Generator, heavy: float = 1.0) -> np.ndarray:
    n = _samples(0.28)
    t = _time(n)
    y = np.zeros(n)
    base = float(rng.uniform(250.0, 340.0))
    modes = [(1.0, 0.45, 0.050), (2.15, 0.25, 0.030), (4.30, 0.14, 0.018),
             (7.40, 0.07, 0.010)]
    for ratio, amp, tau in modes:
        f = base * ratio * float(rng.uniform(0.96, 1.04))
        if f >= 0.45 * SR:
            continue
        y += (heavy * amp * float(rng.uniform(0.8, 1.2))
              * np.sin(TAU * f * t + float(rng.uniform(0.0, TAU)))
              * np.exp(-t / (tau * float(rng.uniform(0.8, 1.25)))))
    # Low wheel/joint thud: a damped sine plus a short noise body.
    y += _damped_tone(t, float(rng.uniform(48.0, 72.0)), float(rng.uniform(0.040, 0.070)),
                      heavy * 0.90)
    nd = _samples(0.17)
    kd = _damped_noise(rng, 70, 250, float(rng.uniform(0.040, 0.075)), order=1.5)
    Ld = min(nd, kd.size)
    y[:Ld] += heavy * 0.66 * kd[:Ld]
    nk = _samples(0.014)
    tk = np.arange(nk) / SR
    click = _band_noise(rng, nk, 1100, 7000, order=1.3)
    click *= np.exp(-tk / float(rng.uniform(0.0008, 0.0022)))
    y[:nk] += 0.65 * click
    nm = _samples(0.05)
    tm = np.arange(nm) / SR
    mid = _band_noise(rng, nm, 320, 1800, order=1.5)
    mid *= np.exp(-tm / float(rng.uniform(0.006, 0.014)))
    y[:nm] += 0.35 * mid
    y -= y.mean()
    return y / max(float(np.max(np.abs(y))), 1e-15)


def synth_train(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    period = T / 32.0
    offsets = np.array([0.06, 0.22, 0.87, 1.03])
    pattern = np.array([1.0, 0.86, 0.95, 0.82])
    clacks = np.zeros(n)
    for cycle in range(32):
        cycle_mod = float(np.exp(rng.normal(0.0, 0.06)))
        for j, off in enumerate(offsets):
            tm = (cycle * period + float(off) + float(rng.normal(0.0, 0.003))) % T
            gain = float(pattern[j]) * cycle_mod * float(np.exp(rng.normal(0.0, 0.08)))
            sig = _rail_clack(rng, heavy=1.0 if j in (0, 2) else 0.86)
            _place_wrap(clacks, int(round(tm * SR)), sig, gain)

    slow = _lognormal_envelope(rng, n, 0.18, 0.08)
    rum = _band_noise(rng, n, 36, 230, order=2.0, slope=-2.5) * slow
    pulse_mod = 1.0 + 0.05 * np.sin(TAU * 64.0 * t / T + 0.7)
    rum *= pulse_mod
    rolling = _band_noise(rng, n, 230, 1900, order=2.0, slope=-3.3)
    rolling *= _lognormal_envelope(rng, n, 0.22, 0.08)
    hiss = _band_noise(rng, n, 1500, 4800, order=2.0, slope=-5.0)
    hiss *= _lognormal_envelope(rng, n, 0.17, 0.08)

    mix = (_unit(rum) + 0.36 * _unit(rolling) + 0.11 * _unit(hiss)
           + 0.48 * _unit(clacks))
    return _level_loop(mix, -20.0)


def synth_carriage(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    slow = _lognormal_envelope(rng, n, 0.18, 0.07)
    rum = _band_noise(rng, n, 28, 160, order=2.0, slope=-2.6) * slow
    ph_a, ph_b = rng.uniform(0.0, TAU, 2)
    rum *= (1.0 + 0.08 * np.sin(TAU * 88.0 * t / T + ph_a)
            + 0.04 * np.sin(TAU * 91.0 * t / T + ph_b))
    mid = _band_noise(rng, n, 150, 650, order=2.0, slope=-3.0)
    mid *= _lognormal_envelope(rng, n, 0.24, 0.06)
    mid *= 1.0 + 0.05 * np.sin(TAU * 74.0 * t / T + 0.3)
    air = _band_noise(rng, n, 600, 3400, order=2.0, slope=-5.0)
    air *= _lognormal_envelope(rng, n, 0.15, 0.10)
    drone = np.zeros(n)
    for freq, amp, phase in [(56, 0.55, 0.2), (55, 0.26, 1.3), (110, 0.42, 0.7),
                             (165, 0.22, 2.1), (222, 0.11, 0.4), (277, 0.06, 1.8)]:
        drone += amp * np.sin(TAU * freq * t + phase)
    drone *= 1.0 + 0.10 * np.sin(TAU * 3.0 * t / T + 0.5)
    mix = (_unit(rum) + 0.52 * _unit(mid) + 0.23 * _unit(air)
           + 0.12 * _unit(drone))
    return _level_loop(mix, -19.9)


def _cricket_call(rng: np.random.Generator, n: int, T: float, freq: float,
                  chirp_count: int, pulse_rate: float, window_s: float,
                  offset_s: float) -> np.ndarray:
    t = _time(n)
    period = T / chirp_count
    local = (t - offset_s) % period
    win = np.where(local < window_s, np.sin(np.pi * local / window_s) ** 2, 0.0)
    pulse_hz = round(pulse_rate * T) / T
    pulse_phase = float(rng.uniform(0.0, TAU))
    pulses = (0.5 - 0.5 * np.cos(TAU * pulse_hz * t + pulse_phase)) ** 1.25
    gate = win * pulses
    wcount = int(round(float(rng.uniform(1.5, 2.3)) * T))
    fmod = wcount / T
    depth = float(rng.uniform(5.0, 16.0))
    mod_phase = float(rng.uniform(0.0, TAU))
    phase = (TAU * freq * t + (depth / fmod) * np.sin(TAU * fmod * t + mod_phase)
             + float(rng.uniform(0.0, TAU)))
    carrier = np.sin(phase) + 0.06 * np.sin(2.0 * phase + float(rng.uniform(0.0, TAU)))
    return _unit(gate * carrier)


def synth_insect(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)

    a1 = _cricket_call(rng, n, T, 4480.0, chirp_count=83, pulse_rate=38.0,
                       window_s=0.150, offset_s=float(rng.uniform(0.0, T / 83)))
    a2 = _cricket_call(rng, n, T, 4960.0, chirp_count=101, pulse_rate=43.0,
                       window_s=0.112, offset_s=float(rng.uniform(0.0, T / 101)))

    groups = 40
    period = T / groups
    offset = float(rng.uniform(0.0, period))
    local = (t - offset) % period
    gate = np.zeros(n)
    for j in range(3):
        d = (local - (0.085 + j * 0.108) + 0.5 * period) % period - 0.5 * period
        gate += np.cos(0.5 * np.pi * np.clip(np.abs(d) / 0.060, 0.0, 1.0)) ** 2
    rapid_hz = round(176.0 * T) / T
    gate *= 0.70 + 0.30 * (0.5 + 0.5 * np.cos(TAU * rapid_hz * t
                                               + float(rng.uniform(0.0, TAU))))
    b_band = _band_noise(rng, n, 5600, 7600, order=2.0, slope=-1.0)
    stem_b = _unit(b_band * gate)

    c_band = _band_noise(rng, n, 5500, 8600, order=2.0, slope=-1.5)
    am_hz = round(92.0 * T) / T
    am = 0.55 + 0.45 * (0.5 + 0.5 * np.cos(TAU * am_hz * t
                                           + float(rng.uniform(0.0, TAU)))) ** 1.5
    slow_c = np.exp(0.28 * _smooth_noise(rng, n, 0.22, 1.0))
    slow_c /= slow_c.mean()
    stem_c = _unit(c_band * am * slow_c)
    low_bed = _band_noise(rng, n, 140, 900, order=2.0, slope=-4.0)

    mix = (0.12 * a1 + 0.08 * a2 + 0.13 * stem_b + 0.28 * stem_c
           + 0.16 * low_bed)
    return _level_loop(mix, -21.5)


def synth_lake(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    slow = _lognormal_envelope(rng, n, 0.16, 0.12)
    low = _band_noise(rng, n, 85, 620, order=2.0, slope=-3.2) * (slow ** 0.9)
    mid = _band_noise(rng, n, 400, 2300, order=2.0, slope=-3.0) * (slow ** 1.05)

    wave = np.zeros(n)
    count = 34
    centers = np.sort(rng.uniform(0.0, T, count))
    for c in centers:
        dur = float(rng.uniform(0.45, 1.25))
        m = _samples(dur)
        lt = _time(m)
        peak = dur * float(rng.uniform(0.25, 0.42))
        env = _asym_bump_local(lt, peak, float(rng.uniform(0.12, 0.25)),
                               float(rng.uniform(0.22, 0.42)))
        env *= _fade_window(m, 0.09, 0.16)
        sig = (_band_noise(rng, m, float(rng.uniform(300.0, 550.0)),
                           float(rng.uniform(2200.0, 4800.0)), order=1.8, slope=-2.6)
               + 0.28 * _band_noise(rng, m, 90.0, 450.0, order=2.0, slope=-3.0))
        _place_wrap(wave, int(round(((c - peak) % T) * SR)), sig * env,
                    float(np.exp(rng.normal(-0.15, 0.32))))

    plops = np.zeros(n)
    for _ in range(16):
        c = float(rng.uniform(0.0, T))
        dur = float(rng.uniform(0.035, 0.080))
        freq = float(np.exp(rng.uniform(math.log(600.0), math.log(1300.0))))
        sig = _water_bubble(rng, freq, dur, float(rng.uniform(1.18, 1.45)))
        _place_wrap(plops, int(c * SR), sig, float(np.exp(rng.normal(-0.1, 0.3))))

    mix = (0.55 * _unit(low) + 0.80 * _unit(mid) + 0.57 * _unit(wave)
           + 0.16 * _unit(plops))
    return _level_loop(mix, -21.0)


def synth_snow(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    slow1 = _lognormal_envelope(rng, n, 0.10, 0.13)
    slow2 = _lognormal_envelope(rng, n, 0.16, 0.10)
    slow3 = _lognormal_envelope(rng, n, 0.08, 0.12)
    hi = _band_noise(rng, n, 1800, 9000, order=2.0, slope=-3.2) * slow1
    hi *= np.exp(0.06 * _smooth_noise(rng, n, 32.0, 1.0))
    mid_air = _band_noise(rng, n, 600, 3600, order=2.0, slope=-4.2) * slow2
    low_air = _band_noise(rng, n, 120, 850, order=2.0, slope=-5.0) * slow3

    puffs = np.zeros(n)
    for _ in range(95):
        dur = float(rng.uniform(0.025, 0.075))
        k = _grain_kernel(rng, dur, float(rng.uniform(2500.0, 4200.0)),
                          float(rng.uniform(6500.0, 9000.0)), order=1.6)
        _place_wrap(puffs, int(rng.uniform(0.0, T) * SR), k,
                    float(np.exp(rng.normal(-0.2, 0.3))))

    mix = (_unit(hi) + 0.42 * _unit(mid_air) + 0.10 * _unit(low_air)
           + 0.14 * _unit(puffs))
    return _level_loop(mix, -21.4)


def synth_pine(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    env = _gust_envelope(rng, n, mean_gap_s=6.0, base=0.24,
                         left=(1.3, 2.5), right=(1.7, 3.2), amp=(0.45, 0.85),
                         micro_depth=0.06, micro_cutoff_hz=1.0)
    texture = np.exp(0.10 * _smooth_noise(rng, n, 38.0, 1.0))
    hiss = _band_noise(rng, n, 1700, 6500, order=2.0, slope=-2.4)
    hiss *= (env ** 1.10) * texture
    low = _band_noise(rng, n, 85, 520, order=2.0, slope=-3.1) * (env ** 0.95)
    mid = _band_noise(rng, n, 500, 1800, order=2.0, slope=-3.3)
    mid *= env * np.sqrt(texture)

    phase_a, phase_b = rng.uniform(0.0, TAU, 2)
    log2_center = (math.log2(760.0)
                   + 0.20 * np.sin(TAU * 2.0 * t / T + phase_a)
                   + 0.10 * np.sin(TAU * 3.0 * t / T + phase_b)
                   + 0.05 * np.sin(TAU * 5.0 * t / T + 0.5))
    sough = _moving_formant_noise(rng, n, log2_center,
                                  np.geomspace(400.0, 1500.0, 8),
                                  width_oct=0.30, band_halfwidth_oct=0.19)
    sough *= env ** 1.35

    kernels = []
    for _ in range(24):
        kernels.append(_grain_kernel(
            rng, float(np.exp(rng.uniform(math.log(0.004), math.log(0.024)))),
            float(rng.uniform(2400.0, 4200.0)), float(rng.uniform(6000.0, 9500.0)),
            order=1.4))
    needle = np.zeros(n)
    candidates = int(round(seconds * 48))
    positions = rng.integers(0, n, candidates)
    prob = (env / env.max()) ** 1.3
    accept = rng.random(candidates) < prob[positions]
    for pos, ok in zip(positions, accept):
        if not ok:
            continue
        k = kernels[int(rng.integers(0, len(kernels)))]
        _place_wrap(needle, int(pos), k, float(np.exp(rng.normal(0.0, 0.42))))

    mix = (0.44 * _unit(low) + 0.34 * _unit(mid) + 1.0 * _unit(hiss)
           + 0.48 * _unit(sough) + 0.22 * _unit(needle))
    return _level_loop(mix, -21.3)


def synth_blizzard(rng: np.random.Generator, seconds: float) -> np.ndarray:
    T = float(seconds)
    n = _samples(seconds)
    t = _time(n)
    env = _gust_envelope(rng, n, mean_gap_s=6.2, base=0.22,
                         left=(1.2, 2.2), right=(1.7, 3.0), amp=(0.7, 1.2),
                         micro_depth=0.15, micro_cutoff_hz=0.9)
    low = _band_noise(rng, n, 35, 280, order=2.0, slope=-2.5) * (env ** 0.80)
    mid_air = _band_noise(rng, n, 240, 1500, order=2.0, slope=-2.8) * env
    mid_air *= np.exp(0.08 * _smooth_noise(rng, n, 1.4, 1.0))

    pa, pb, pc = rng.uniform(0.0, TAU, 3)
    log2_c1 = (math.log2(760.0) + 0.27 * np.sin(TAU * 2.0 * t / T + pa)
               + 0.14 * np.sin(TAU * 3.0 * t / T + pb)
               + 0.06 * np.sin(TAU * 5.0 * t / T + pc))
    howl = _moving_formant_noise(rng, n, log2_c1,
                                 np.geomspace(280.0, 1800.0, 10),
                                 width_oct=0.19, band_halfwidth_oct=0.14)
    howl *= env ** 1.2

    pd = float(rng.uniform(0.0, TAU))
    log2_c2 = (math.log2(1350.0) + 0.24 * np.sin(TAU * 3.0 * t / T + pd)
               + 0.12 * np.sin(TAU * 4.0 * t / T + pc))
    howl2 = _moving_formant_noise(rng, n, log2_c2,
                                  np.geomspace(900.0, 3000.0, 8),
                                  width_oct=0.18, band_halfwidth_oct=0.13)
    howl2 *= env ** 1.45

    snow = _band_noise(rng, n, 1700, 9000, order=2.0, slope=-2.2)
    snow *= (env ** 1.45) * np.exp(0.23 * _smooth_noise(rng, n, 42.0, 1.0))

    grains = np.zeros(n)
    candidates = int(round(seconds * 75))
    positions = rng.integers(0, n, candidates)
    prob = (env / env.max()) ** 1.2
    accept = rng.random(candidates) < prob[positions]
    for pos, ok in zip(positions, accept):
        if not ok:
            continue
        tau = float(rng.uniform(0.00015, 0.0008))
        freq = float(np.exp(rng.uniform(math.log(3200.0), math.log(10000.0))))
        L = max(5, int(math.ceil(tau * SR * 5.5)) + 1)
        lt = np.arange(L) / SR
        sig = np.sin(TAU * freq * lt) * np.exp(-lt / tau)
        _place_wrap(grains, int(pos), sig, float(np.exp(rng.normal(0.0, 0.4))))

    drift = np.zeros(n)
    candidates = int(round(seconds * 22))
    positions = rng.integers(0, n, candidates)
    prob = (env / env.max()) ** 1.5
    accept = rng.random(candidates) < prob[positions]
    for pos, ok in zip(positions, accept):
        if not ok:
            continue
        k = _grain_kernel(rng, float(rng.uniform(0.03, 0.14)),
                          float(rng.uniform(2600.0, 4200.0)),
                          float(rng.uniform(7500.0, 9500.0)), order=1.6)
        _place_wrap(drift, int(pos), k, float(np.exp(rng.normal(-0.2, 0.3))))

    mix = (1.0 * _unit(low) + 0.72 * _unit(mid_air) + 0.55 * _unit(howl)
           + 0.16 * _unit(howl2) + 0.47 * _unit(snow)
           + 0.133 * _unit(grains) + 0.133 * _unit(drift))
    return _level_loop(mix, -20.0)


# ---------------------------------------------------------------------------
# Random events (each has at least three distinct recipe variants)
# ---------------------------------------------------------------------------

def _lobe(t: np.ndarray, start: float, rise: float, tau: float) -> np.ndarray:
    u = np.where(t > start, t - start, 0.0)
    return (1.0 - np.exp(-u / rise)) * np.exp(-u / tau)


def _delay_local(x: np.ndarray, lag_s: float) -> np.ndarray:
    k = max(0, _samples(lag_s))
    y = np.zeros_like(x)
    if 0 < k < x.size:
        y[k:] = x[:-k]
    elif k == 0:
        y[:] = x
    return y


def _turbulence(rng: np.random.Generator, n: int, cutoff_hz: float,
                depth: float) -> np.ndarray:
    return np.maximum(0.15, 1.0 + depth * _smooth_noise(rng, n, cutoff_hz, 1.0))


def synth_thunder(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    t = _time(n)
    if variant == 0:
        lobes = [(0.35, 0.20, 0.65, 1.00), (1.00, 0.25, 1.05, 0.82),
                 (2.00, 0.32, 1.30, 0.62), (3.10, 0.35, 1.00, 0.40),
                 (4.00, 0.32, 0.85, 0.26)]
        crack = (0.38, 0.04, 0.22, 0.10)
        fade_out = 0.55
        mid_weight, tear_weight, tear_hi = 0.56, 0.17, 760.0
    elif variant == 1:
        lobes = [(0.18, 0.035, 0.26, 0.75), (0.34, 0.12, 0.80, 0.95),
                 (1.10, 0.24, 1.30, 0.90), (2.20, 0.34, 1.65, 0.72),
                 (3.50, 0.42, 1.80, 0.52), (4.75, 0.36, 1.30, 0.30)]
        crack = (0.19, 0.018, 0.26, 0.50)
        fade_out = 0.65
        mid_weight, tear_weight, tear_hi = 0.80, 0.43, 1600.0
    else:
        lobes = [(0.50, 0.28, 0.70, 0.70), (1.25, 0.35, 1.15, 0.86),
                 (2.35, 0.42, 1.40, 0.95), (3.55, 0.44, 1.55, 0.80),
                 (4.75, 0.48, 1.65, 0.58), (5.85, 0.44, 1.20, 0.34)]
        crack = (0.36, 0.035, 0.35, 0.22)
        fade_out = 0.80
        mid_weight, tear_weight, tear_hi = 0.90, 0.31, 1100.0

    low_env = sum(amp * _lobe(t, start, rise, tau)
                  for start, rise, tau, amp in lobes)
    mid_env = _delay_local(low_env, 0.06 + 0.03 * variant)
    tear_env = _delay_local(low_env, 0.12 + 0.05 * variant) ** 1.15
    crack_env = crack[3] * _lobe(t, crack[0], crack[1], crack[2])

    low_raw = _band_noise(rng, n, 22, 105, order=2.0, slope=-2.0)
    low_raw *= low_env * _turbulence(rng, n, 4.8 + 0.5 * variant, 0.20)
    mid_raw = _band_noise(rng, n, 55, 280, order=2.0, slope=-2.5)
    mid_raw *= mid_env * _turbulence(rng, n, 7.0, 0.18)
    tear_raw = _band_noise(rng, n, 175, tear_hi, order=2.0, slope=-3.3)
    tear_raw *= tear_env * _turbulence(rng, n, 10.0, 0.18)
    crack_raw = _band_noise(rng, n, 280, 2300, order=2.0, slope=-3.0) * crack_env

    scale = max(_rms(low_raw), 1e-15)
    mix = (low_raw / scale + mid_weight * mid_raw / max(_rms(mid_raw), 1e-15)
           + tear_weight * tear_raw / max(_rms(tear_raw), 1e-15)
           + 0.75 * crack_raw / scale)
    mix = _fade_edges(mix, 0.02, fade_out)
    return _level_event(mix, -20.0, -4.0, 0.004, 0.012)


def _tonal_note(rng: np.random.Generator, dur: float,
                f_points: Sequence[tuple[float, float]],
                a_points: Sequence[tuple[float, float]],
                harmonics: Sequence[float] = (1.0,),
                vibrato_hz: float = 0.0, vibrato_frac: float = 0.0,
                tremolo_hz: float = 0.0, tremolo_depth: float = 0.0,
                breath_gain: float = 0.0,
                breath_band: tuple[float, float] = (1500.0, 5000.0),
                f_smooth_s: float = 0.012, a_smooth_s: float = 0.006) -> np.ndarray:
    n = max(96, int(round(dur * SR)))
    u = np.arange(n) / max(1, n - 1)
    t = np.arange(n) / SR
    f = np.exp(np.interp(u, [p[0] for p in f_points], [math.log(p[1]) for p in f_points]))
    if f_smooth_s > 0.0:
        f = _smooth_1d(f, f_smooth_s)
    if vibrato_hz:
        f *= 1.0 + vibrato_frac * np.sin(TAU * vibrato_hz * t
                                        + float(rng.uniform(0.0, TAU)))
    phase = TAU * np.cumsum(f) / SR + float(rng.uniform(0.0, TAU))
    y = np.zeros(n)
    for k, w in enumerate(harmonics, start=1):
        if k * float(np.max(f)) < 0.45 * SR:
            y += w * np.sin(k * phase + (0.0 if k == 1 else 0.11 * k))
    y = _unit(y)
    if breath_gain > 0.0:
        br = _band_noise(rng, n, breath_band[0], breath_band[1], order=1.5, slope=-2.0)
        y = _unit(y + breath_gain * br)
    if tremolo_hz:
        y *= 1.0 + tremolo_depth * np.sin(TAU * tremolo_hz * t
                                          + float(rng.uniform(0.0, TAU)))
    env = _curve(u, a_points)
    if a_smooth_s > 0.0:
        env = _smooth_1d(env, a_smooth_s)
    env = np.maximum(env, 0.0)
    y *= env
    return y * _fade_window(n, 0.0025, 0.004)


def synth_gull(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    buf = np.zeros(n)
    if variant == 0:
        note = _tonal_note(
            rng, 1.00,
            [(0.0, 1080.0), (0.08, 1440.0), (0.28, 1270.0), (0.56, 1080.0),
             (0.80, 880.0), (1.0, 740.0)],
            [(0.0, 0.0), (0.035, 0.35), (0.12, 0.92), (0.30, 1.0),
             (0.55, 0.85), (0.78, 0.55), (0.94, 0.25), (1.0, 0.0)],
            harmonics=(1.0, 0.50, 0.30, 0.16, 0.08, 0.04),
            tremolo_hz=64.0, tremolo_depth=0.075,
            breath_gain=0.085, breath_band=(1500.0, 5200.0), a_smooth_s=0.008)
        _place_linear(buf, _samples(0.010), note, 1.0)
    elif variant == 1:
        note1 = _tonal_note(
            rng, 0.345,
            [(0.0, 1380.0), (0.12, 1680.0), (0.30, 1880.0), (0.58, 1600.0),
             (0.82, 1250.0), (1.0, 1080.0)],
            [(0.0, 0.0), (0.06, 0.55), (0.20, 1.0), (0.55, 0.90),
             (0.82, 0.45), (1.0, 0.0)],
            harmonics=(1.0, 0.44, 0.25, 0.13, 0.06),
            tremolo_hz=80.0, tremolo_depth=0.08, breath_gain=0.070,
            breath_band=(1500.0, 5200.0))
        note2 = _tonal_note(
            rng, 0.295,
            [(0.0, 1220.0), (0.12, 1450.0), (0.30, 1620.0), (0.60, 1370.0),
             (0.85, 1030.0), (1.0, 860.0)],
            [(0.0, 0.0), (0.06, 0.50), (0.20, 0.95), (0.55, 0.86),
             (0.82, 0.40), (1.0, 0.0)],
            harmonics=(1.0, 0.42, 0.23, 0.11, 0.05),
            tremolo_hz=74.0, tremolo_depth=0.07, breath_gain=0.070,
            breath_band=(1500.0, 5200.0))
        _place_linear(buf, _samples(0.005), note1, 0.92)
        _place_linear(buf, _samples(0.400), note2, 0.88)
        del note1, note2
    else:
        bases = [1520.0, 1400.0, 1280.0, 1160.0]
        starts = [0.030, 0.350, 0.670, 0.990]
        gains = [1.0, 0.88, 0.80, 0.68]
        for base, start, gain in zip(bases, starts, gains):
            note = _tonal_note(
                rng, 0.30,
                [(0.0, 0.86 * base), (0.15, 1.20 * base), (0.35, 1.06 * base),
                 (0.65, 0.93 * base), (0.85, 0.77 * base), (1.0, 0.66 * base)],
                [(0.0, 0.0), (0.05, 0.60), (0.16, 1.0), (0.50, 0.82),
                 (0.80, 0.45), (1.0, 0.0)],
                harmonics=(1.0, 0.42, 0.22, 0.11, 0.05),
                tremolo_hz=58.0, tremolo_depth=0.08, breath_gain=0.080,
                breath_band=(1500.0, 5200.0))
            _place_linear(buf, _samples(start), note, gain)
    buf = _fade_edges(buf, 0.004, 0.014)
    return _level_event(buf, -20.0, -4.0, 0.004, 0.012)


def synth_bird(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    buf = np.zeros(n)
    harmonics = (1.0, 0.07, 0.02)
    breath = (2500.0, 6000.0)
    if variant == 0:
        note1 = _tonal_note(
            rng, 0.35,
            [(0.0, 3000.0), (0.20, 3350.0), (0.70, 3900.0), (0.90, 4050.0),
             (1.0, 3850.0)],
            [(0.0, 0.0), (0.08, 0.70), (0.30, 1.0), (0.65, 0.85),
             (0.90, 0.35), (1.0, 0.0)],
            harmonics=harmonics, breath_gain=0.045, breath_band=breath,
            vibrato_hz=22.0, vibrato_frac=0.004)
        note2 = _tonal_note(
            rng, 0.36,
            [(0.0, 3800.0), (0.15, 3600.0), (0.50, 3100.0), (0.80, 2750.0),
             (1.0, 2500.0)],
            [(0.0, 0.0), (0.06, 0.70), (0.24, 1.0), (0.62, 0.82),
             (0.88, 0.30), (1.0, 0.0)],
            harmonics=harmonics, breath_gain=0.040, breath_band=breath,
            vibrato_hz=19.0, vibrato_frac=0.003)
        _place_linear(buf, _samples(0.020), note1, 0.90)
        _place_linear(buf, _samples(0.430), note2, 0.86)
    elif variant == 1:
        pattern = [(3600, 4350, 3950), (4050, 4550, 3750), (3450, 4050, 3500),
                   (3850, 4500, 4050), (3600, 4250, 3500), (4000, 4650, 3850),
                   (3300, 3900, 3100)]
        for i, (fa, fb, fc) in enumerate(pattern):
            note = _tonal_note(
                rng, 0.115,
                [(0.0, fa), (0.35, fb), (0.75, 0.5 * (fb + fc)), (1.0, fc)],
                [(0.0, 0.0), (0.12, 0.80), (0.35, 1.0), (0.65, 0.80),
                 (0.88, 0.35), (1.0, 0.0)],
                harmonics=harmonics, breath_gain=0.040, breath_band=breath,
                f_smooth_s=0.006, a_smooth_s=0.004)
            _place_linear(buf, _samples(0.055 + i * 0.160), note, 0.90 - 0.03 * i)
    else:
        # Five-part invented whistle phrase: rise, fall, rise, quick trill, fall.
        specs = [
            (0.035, 0.26, [(0.0, 2850.0), (0.45, 3450.0), (1.0, 3200.0)], 0.82),
            (0.340, 0.22, [(0.0, 4100.0), (0.35, 3600.0), (1.0, 3000.0)], 0.76),
            (0.600, 0.28, [(0.0, 3300.0), (0.75, 4000.0), (1.0, 4500.0)], 0.82),
        ]
        for start, dur, fp, gain in specs:
            note = _tonal_note(
                rng, dur, fp,
                [(0.0, 0.0), (0.06, 0.7), (0.24, 1.0), (0.65, 0.82),
                 (0.9, 0.3), (1.0, 0.0)],
                harmonics=harmonics, breath_gain=0.040, breath_band=breath,
                vibrato_hz=20.0, vibrato_frac=0.004)
            _place_linear(buf, _samples(start), note, gain)
        for k in range(4):
            fa, fb = (3800.0, 4520.0) if k % 2 == 0 else (4500.0, 3820.0)
            note = _tonal_note(
                rng, 0.052,
                [(0.0, fa), (0.45, fb), (1.0, 0.88 * fb)],
                [(0.0, 0.0), (0.14, 0.8), (0.4, 1.0), (0.75, 0.55), (1.0, 0.0)],
                harmonics=harmonics, breath_gain=0.035, breath_band=breath,
                f_smooth_s=0.004, a_smooth_s=0.003)
            _place_linear(buf, _samples(0.940 + k * 0.075), note, 0.66)
        note = _tonal_note(
            rng, 0.30,
            [(0.0, 3600.0), (0.25, 3450.0), (0.65, 3250.0), (1.0, 2750.0)],
            [(0.0, 0.0), (0.06, 0.7), (0.22, 1.0), (0.55, 0.82),
             (0.84, 0.35), (1.0, 0.0)],
            harmonics=harmonics, breath_gain=0.045, breath_band=breath,
            vibrato_hz=18.0, vibrato_frac=0.006)
        _place_linear(buf, _samples(1.230), note, 0.88)
    buf = _fade_edges(buf, 0.004, 0.014)
    return _level_event(buf, -20.0, -4.0, 0.004, 0.012)


def _wood_pop(rng: np.random.Generator, low_weight: float = 1.0,
              brightness: float = 1.0) -> np.ndarray:
    n = _samples(0.085)
    t = _time(n)
    y = np.zeros(n)
    for lo, hi, tau, gain in [
        (70.0, 380.0, float(rng.uniform(0.008, 0.020)), 1.0),
        (500.0, 3000.0, float(rng.uniform(0.0025, 0.0060)), 0.9),
        (2500.0, 10000.0, float(rng.uniform(0.0005, 0.0014)), 0.6),
    ]:
        d = _damped_noise(rng, lo, hi, tau, order=1.5)
        L = min(n, d.size)
        shaped_gain = gain
        if lo < 400.0:
            shaped_gain *= low_weight
        elif lo > 2000.0:
            shaped_gain *= brightness
        y[:L] += shaped_gain * d[:L]
    f_low = float(rng.uniform(95.0, 240.0))
    y += (0.45 * low_weight * np.sin(TAU * f_low * t)
          * np.exp(-t / float(rng.uniform(0.012, 0.025))))
    for _ in range(3):
        f = float(rng.uniform(480.0, 1800.0))
        tau = float(rng.uniform(0.010, 0.032))
        y += 0.26 * np.sin(TAU * f * t + float(rng.uniform(0.0, TAU))) * np.exp(-t / tau)
    y -= y.mean()
    return y / max(float(np.max(np.abs(y))), 1e-15)


def _micro_tick(rng: np.random.Generator) -> np.ndarray:
    dur = float(rng.uniform(0.004, 0.012))
    return _grain_kernel(rng, dur, float(rng.uniform(2500.0, 4500.0)),
                         float(rng.uniform(8000.0, 11000.0)), order=1.3)


def synth_crackle(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    buf = np.zeros(n)
    if variant == 0:
        pops = [(0.012, 0.85), (0.165, 0.22)]
        ticks = [(0.085, 0.30), (0.115, 0.22), (0.140, 0.15), (0.200, 0.10)]
    elif variant == 1:
        pops = [(0.012, 0.60), (0.128, 1.0), (0.335, 0.32)]
        ticks = [(0.085, 0.30), (0.235, 0.26), (0.280, 0.18), (0.400, 0.10),
                 (0.424, 0.08)]
    else:
        pops = [(0.012, 0.55), (0.085, 0.85), (0.172, 0.40), (0.245, 1.0),
                (0.365, 0.50), (0.485, 0.72), (0.600, 0.30), (0.690, 0.40)]
        ticks = [(0.060, 0.22), (0.135, 0.30), (0.215, 0.20), (0.300, 0.25),
                 (0.410, 0.18), (0.540, 0.16), (0.655, 0.13), (0.755, 0.10)]
    if variant == 0:
        pop_shape = (0.72, 1.15)  # crisp, bright single snap
    elif variant == 1:
        pop_shape = (1.15, 0.72)  # heavier/thumpier double pop
    else:
        pop_shape = (0.92, 0.95)  # medium cluster with more bright micro ticks
    for at, gain in pops:
        pop = _wood_pop(rng, low_weight=pop_shape[0], brightness=pop_shape[1])
        g = gain * float(np.exp(rng.normal(0.0, 0.12)))
        _place_linear(buf, _samples(at), pop, g)
    for at, gain in ticks:
        tick = _micro_tick(rng)
        g = gain * float(np.exp(rng.normal(0.0, 0.20)))
        _place_linear(buf, _samples(at), tick, g)
    buf = _fade_edges(buf, 0.002, 0.014)
    return _level_event(buf, -20.0, -4.0, 0.003, 0.012)


def _paper_env(u: np.ndarray, points: Sequence[tuple[float, float]]) -> np.ndarray:
    e = np.maximum(_curve(u, points), 0.0)
    return np.maximum(_smooth_1d(e, 0.006), 0.0)


def synth_page(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    u = np.arange(n) / max(1, n - 1)
    if variant == 0:
        body_pts = [(0.0, 0.0), (0.06, 0.10), (0.20, 0.55), (0.38, 0.95),
                    (0.58, 0.62), (0.80, 0.22), (1.0, 0.0)]
        crisp_pts = [(0.0, 0.0), (0.05, 0.06), (0.17, 0.35), (0.31, 1.0),
                     (0.46, 0.72), (0.62, 0.33), (0.82, 0.08), (1.0, 0.0)]
        low_pts = [(0.0, 0.0), (0.10, 0.35), (0.27, 0.85), (0.50, 0.45),
                   (0.80, 0.10), (1.0, 0.0)]
    elif variant == 1:
        body_pts = [(0.0, 0.0), (0.07, 0.16), (0.19, 0.62), (0.29, 0.95),
                    (0.39, 0.60), (0.48, 0.35), (0.58, 0.80), (0.69, 0.95),
                    (0.81, 0.52), (0.93, 0.15), (1.0, 0.0)]
        crisp_pts = [(0.0, 0.0), (0.05, 0.05), (0.16, 0.35), (0.25, 0.95),
                     (0.34, 0.55), (0.44, 0.30), (0.55, 0.75), (0.65, 1.0),
                     (0.76, 0.45), (0.89, 0.12), (1.0, 0.0)]
        low_pts = [(0.0, 0.0), (0.10, 0.30), (0.26, 0.80), (0.42, 0.55),
                   (0.55, 0.35), (0.68, 0.75), (0.82, 0.35), (1.0, 0.0)]
    else:
        body_pts = [(0.0, 0.0), (0.06, 0.16), (0.16, 0.55), (0.26, 0.92),
                    (0.36, 0.66), (0.47, 0.50), (0.57, 0.83), (0.67, 1.0),
                    (0.79, 0.60), (0.91, 0.20), (1.0, 0.0)]
        crisp_pts = [(0.0, 0.0), (0.04, 0.05), (0.12, 0.32), (0.21, 0.90),
                     (0.29, 0.70), (0.37, 0.40), (0.46, 0.82), (0.55, 0.96),
                     (0.64, 0.42), (0.75, 0.22), (0.86, 0.07), (1.0, 0.0)]
        low_pts = [(0.0, 0.0), (0.07, 0.40), (0.17, 0.86), (0.30, 0.75),
                   (0.42, 0.45), (0.55, 0.52), (0.68, 0.70), (0.82, 0.28),
                   (1.0, 0.0)]

    low_env = _paper_env(u, low_pts)
    body_env = _paper_env(u, body_pts)
    crisp_env = _paper_env(u, crisp_pts)
    low = _band_noise(rng, n, 100, 550, order=1.5, slope=-2.0) * low_env
    body = _band_noise(rng, n, 450, 2500, order=1.5, slope=-2.0) * body_env
    crisp = _band_noise(rng, n, 2000, 9500, order=1.5, slope=-2.0) * crisp_env
    texture = np.clip(1.0 + 0.16 * _smooth_noise(rng, n, 45.0, 1.0), 0.25, 1.8)
    body *= texture
    crisp *= np.exp(0.08 * _smooth_noise(rng, n, 30.0, 1.0))

    p = 0.00035 + 0.0015 * (crisp_env ** 1.3)
    impulses = (rng.random(n) < p).astype(np.float64) * rng.uniform(0.3, 1.0, n)
    kl = max(16, _samples(0.0038))
    kt = np.arange(kl) / SR
    kernel = _band_noise(rng, kl, 2000, 9000, order=1.3) * np.exp(-kt / 0.0008)
    kernel /= max(float(np.max(np.abs(kernel))), 1e-15)
    crack = signal.fftconvolve(impulses, kernel, mode="same")

    # Different paper weights/motion per variant, not only different timing:
    # v1 is crisp/light, v2 is balanced and dry, v3 is a heavier sheet with
    # more low paper flap and a softer upper edge.
    if variant == 0:
        layers = (.32, 0.88, 1.05, 0.32)
    elif variant == 1:
        layers = (.42, 1.00, 0.70, 0.38)
    else:
        layers = (.72, 1.15, 0.55, 0.22)
    mix = (layers[0] * _unit(low) + layers[1] * _unit(body)
           + layers[2] * _unit(crisp) + layers[3] * _unit(crack))
    mix = _fade_edges(mix, 0.004, 0.020)
    return _level_event(mix, -20.0, -4.0, 0.004, 0.012)


def _ceramic_contact(rng: np.random.Generator, base: float, dur: float,
                     ring: float = 1.0) -> np.ndarray:
    n = _samples(dur)
    t = _time(n)
    y = np.zeros(n)
    ratios = [1.0, 1.55, 2.07, 2.66, 3.31, 4.09, 4.92, 5.75]
    base_tau = float(rng.uniform(0.060, 0.110)) * ring
    for ratio in ratios:
        f = base * ratio * float(rng.uniform(0.985, 1.015))
        if f >= 0.45 * SR:
            continue
        amp = (1.0 / ratio ** 0.62) * float(rng.uniform(0.70, 1.30))
        tau = base_tau / ratio ** 0.75 * float(rng.uniform(0.80, 1.20))
        y += amp * np.sin(TAU * f * t + float(rng.uniform(0.0, TAU))) * np.exp(-t / tau)
    nc = min(n, _samples(0.014))
    tc = np.arange(nc) / SR
    click = _band_noise(rng, nc, 2500, 11000, order=1.5)
    click *= np.exp(-tc / float(rng.uniform(0.0005, 0.0016)))
    y[:nc] += 0.95 * click
    nl = min(n, _samples(0.045))
    tl = np.arange(nl) / SR
    low = _band_noise(rng, nl, 350, 2200, order=1.5)
    low *= np.exp(-tl / float(rng.uniform(0.003, 0.009)))
    y[:nl] += 0.30 * low
    y -= y.mean()
    return y / max(float(np.max(np.abs(y))), 1e-15)


def synth_cup(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    buf = np.zeros(n)
    if variant == 0:
        contacts = [(0.025, 2550.0, 0.40, 0.92, 0.82), (0.128, 2700.0, 0.26, 0.16, 0.60)]
    elif variant == 1:
        contacts = [(0.025, 2350.0, 0.42, 0.72, 0.85), (0.150, 1350.0, 0.45, 0.95, 1.22),
                    (0.340, 1420.0, 0.28, 0.28, 0.95), (0.420, 1460.0, 0.22, 0.15, 0.8)]
    else:
        contacts = [(0.020, 1550.0, 0.38, 0.70, 0.90), (0.105, 1650.0, 0.32, 0.58, 0.85),
                    (0.185, 1500.0, 0.32, 0.48, 0.85), (0.280, 1720.0, 0.30, 0.36, 0.80),
                    (0.360, 1590.0, 0.28, 0.25, 0.75), (0.450, 1660.0, 0.25, 0.16, 0.68),
                    (0.555, 2550.0, 0.30, 0.35, 0.70)]
    for at, base, dur, gain, ring in contacts:
        hit = _ceramic_contact(rng, base, dur, ring)
        _place_linear(buf, _samples(at), hit, gain)
    buf = _fade_edges(buf, 0.002, 0.018)
    return _level_event(buf, -20.0, -4.0, 0.003, 0.012)


def _add_damped_burst(out: np.ndarray, start: int, rng: np.random.Generator,
                      lo: float, hi: float, tau: float, gain: float,
                      order: float = 1.5) -> None:
    d = _damped_noise(rng, lo, hi, tau, order)
    L = min(d.size, out.size - start)
    if L > 0:
        out[start:start + L] += gain * d[:L]


def _key_stroke(rng: np.random.Generator, space: bool = False) -> np.ndarray:
    rel = _samples(float(rng.uniform(0.070, 0.090)) if space
                   else float(rng.uniform(0.050, 0.072)))
    rel = max(rel, _samples(0.043))
    L = rel + _samples(0.085)
    y = np.zeros(L)
    t = _time(L)
    # Down-stroke switch/contact click and the plastic keycap "thock".
    _add_damped_burst(y, 0, rng, 1800, 8500, float(rng.uniform(0.0008, 0.0020)),
                      float(rng.uniform(0.70, 1.05)), order=1.3)
    _add_damped_burst(y, 0, rng, 300, 1400, float(rng.uniform(0.006, 0.014)),
                      float(rng.uniform(0.45, 0.70)) if not space else 0.85, order=1.5)
    _add_damped_burst(y, 0, rng, 150, 520,
                      float(rng.uniform(0.025, 0.040)) if space else float(rng.uniform(0.010, 0.020)),
                      0.90 if space else 0.36, order=1.5)
    if space:
        mode_specs = [(float(rng.uniform(220.0, 390.0)), float(rng.uniform(0.022, 0.040)), 0.44),
                      (float(rng.uniform(470.0, 760.0)), float(rng.uniform(0.016, 0.028)), 0.28),
                      (float(rng.uniform(950.0, 1600.0)), float(rng.uniform(0.007, 0.013)), 0.16)]
    else:
        mode_specs = [(float(rng.uniform(520.0, 980.0)), float(rng.uniform(0.010, 0.022)), 0.30),
                      (float(rng.uniform(950.0, 1900.0)), float(rng.uniform(0.006, 0.013)), 0.20),
                      (float(rng.uniform(2600.0, 3900.0)), float(rng.uniform(0.003, 0.006)), 0.07)]
    for f, tau, amp in mode_specs:
        y += amp * np.sin(TAU * f * t + float(rng.uniform(0.0, TAU))) * np.exp(-t / tau)
    # Key return: higher, shorter, intentionally lighter than the down-stroke.
    _add_damped_burst(y, rel, rng, 2300, 8000, float(rng.uniform(0.0008, 0.0018)),
                      float(rng.uniform(0.28, 0.42)), order=1.3)
    _add_damped_burst(y, rel, rng, 500, 1500, float(rng.uniform(0.005, 0.010)),
                      float(rng.uniform(0.12, 0.20)), order=1.5)
    y -= y.mean()
    return y / max(float(np.max(np.abs(y))), 1e-15)


def synth_keys(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    buf = np.zeros(n)
    if variant == 0:
        strokes = [(_samples(0.025), False, 0.92)]
    elif variant == 1:
        strokes = [(_samples(0.025 + i * 0.094 + float(rng.uniform(-0.010, 0.010))), False,
                    float(np.exp(rng.normal(0.0, 0.12)))) for i in range(5)]
    else:
        strokes = [(_samples(0.025 + i * 0.061 + float(rng.uniform(-0.010, 0.010))), False,
                    float(np.exp(rng.normal(0.0, 0.12)))) for i in range(9)]
        strokes.append((_samples(0.610), True, 1.12))
    for at, space, gain in strokes:
        stroke = _key_stroke(rng, space=space)
        _place_linear(buf, at, stroke, gain)
    buf = _fade_edges(buf, 0.002, 0.014)
    return _level_event(buf, -20.0, -4.0, 0.003, 0.012)


def synth_tunnel(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    u = np.arange(n) / max(1, n - 1)
    if variant == 0:
        main = [(0.0, 0.0), (0.06, 0.03), (0.16, 0.30), (0.30, 0.78),
                (0.43, 1.0), (0.58, 0.87), (0.74, 0.52), (0.88, 0.22),
                (0.98, 0.03), (1.0, 0.0)]
        low_pts = [(0.0, 250.0), (0.25, 330.0), (0.50, 500.0), (0.70, 430.0),
                   (0.85, 330.0), (1.0, 280.0)]
        high_pts = [(0.0, 470.0), (0.30, 680.0), (0.55, 1050.0),
                    (0.72, 820.0), (1.0, 520.0)]
        weights = (0.85, 0.90, 0.75, 0.32, 0.22)
    elif variant == 1:
        main = [(0.0, 0.0), (0.05, 0.02), (0.14, 0.25), (0.27, 0.72),
                (0.38, 1.0), (0.48, 0.92), (0.56, 0.72), (0.64, 0.90),
                (0.76, 0.56), (0.88, 0.22), (0.97, 0.04), (1.0, 0.0)]
        low_pts = [(0.0, 280.0), (0.20, 360.0), (0.42, 620.0), (0.58, 500.0),
                   (0.72, 700.0), (0.88, 380.0), (1.0, 300.0)]
        high_pts = [(0.0, 520.0), (0.25, 760.0), (0.45, 1120.0), (0.60, 820.0),
                    (0.75, 1150.0), (0.90, 630.0), (1.0, 500.0)]
        weights = (0.80, 0.95, 0.80, 0.42, 0.32)
    else:
        main = [(0.0, 0.0), (0.08, 0.04), (0.22, 0.35), (0.36, 0.70),
                (0.45, 0.78), (0.52, 0.52), (0.60, 0.46), (0.68, 0.75),
                (0.78, 1.0), (0.87, 0.65), (0.94, 0.28), (0.99, 0.04),
                (1.0, 0.0)]
        low_pts = [(0.0, 230.0), (0.15, 300.0), (0.30, 440.0), (0.42, 340.0),
                   (0.58, 480.0), (0.72, 380.0), (0.86, 470.0), (1.0, 300.0)]
        high_pts = [(0.0, 450.0), (0.20, 650.0), (0.40, 900.0), (0.55, 610.0),
                    (0.70, 860.0), (0.85, 600.0), (1.0, 480.0)]
        weights = (0.90, 0.95, 0.95, 0.30, 0.18)
    w_low, w_mid, w_flo, w_fhi, w_air = weights
    env = np.maximum(_smooth_1d(_curve(u, main), 0.05), 0.0)
    flutter = np.exp(0.15 * _smooth_noise(rng, n, 2.5, 1.0))
    fc_low = _log_freq_curve(u, low_pts, smooth_s=0.05)
    fc_high = _log_freq_curve(u, high_pts, smooth_s=0.05)
    low = _band_noise(rng, n, 38, 160, order=2.0, slope=-2.5) * (env ** 1.05)
    mid = _band_noise(rng, n, 150, 900, order=2.0, slope=-2.7) * (env ** 0.95) * flutter
    flo = _moving_formant_noise(rng, n, np.log2(fc_low), np.geomspace(220.0, 760.0, 8),
                                width_oct=0.22, band_halfwidth_oct=0.16)
    flo *= env ** 1.15
    fhi = _moving_formant_noise(rng, n, np.log2(fc_high), np.geomspace(480.0, 1400.0, 8),
                                width_oct=0.24, band_halfwidth_oct=0.16)
    fhi *= env ** 1.45
    air = _band_noise(rng, n, 1100, 5000, order=2.0, slope=-3.2) * (env ** 1.25) * flutter
    mix = (w_low * _unit(low) + w_mid * _unit(mid) + w_flo * _unit(flo)
           + w_fhi * _unit(fhi) + w_air * _unit(air))
    mix = _fade_edges(mix, 0.015, 0.03)
    return _level_event(mix, -20.0, -4.0, 0.004, 0.012)


def _frog_note(rng: np.random.Generator, dur: float,
               f0_points: Sequence[tuple[float, float]],
               a_points: Sequence[tuple[float, float]],
               pulse_points: Sequence[tuple[float, float]],
               formants: Sequence[tuple[float, float, float]],
               pulse_depth: float = 0.42, breath_gain: float = 0.05,
               source_tilt: float = 0.52) -> np.ndarray:
    n = max(128, _samples(dur))
    u = np.arange(n) / max(1, n - 1)
    f0 = _log_freq_curve(u, f0_points, smooth_s=0.014)
    phase = TAU * np.cumsum(f0) / SR + float(rng.uniform(0.0, TAU))
    k_max = max(3, min(34, int(3600.0 / float(np.max(f0)))))
    phi0 = float(rng.uniform(0.0, TAU))
    src = np.zeros(n)
    for k in range(1, k_max + 1):
        # A flatter-than-saw harmonic tilt leaves room for the vocal-sac/formant
        # peaks around 0.5–2 kHz to give the croak its mid-band "rrk" colour.
        src += (1.0 / k ** source_tilt) * np.sin(k * phase + 0.04 * k * phi0)

    def frog_gain(f: np.ndarray) -> np.ndarray:
        g = _band_gain(f, 55.0, 3600.0, order=1.3, slope=-1.0)
        for fc, bw, w in formants:
            q = fc / bw
            x = np.maximum(f, 1.0) / fc
            peak = 1.0 / np.sqrt(1.0 + (q * (x - 1.0 / x)) ** 2)
            g *= 1.0 + w * peak
        return g

    y = _unit(_fft_apply(src, frog_gain))
    pulse_rate = _smooth_1d(_curve(u, pulse_points), 0.013)
    pulse_phase = TAU * np.cumsum(pulse_rate) / SR
    y *= 1.0 - pulse_depth * (0.5 + 0.5 * np.cos(pulse_phase)) ** 1.4
    y = _unit(y)
    y += breath_gain * _band_noise(rng, n, 220, 1600, order=1.5, slope=-2.0)
    y = _unit(y)
    env = _smooth_1d(np.maximum(_curve(u, a_points), 0.0), 0.008)
    return y * env


def synth_frog(rng: np.random.Generator, seconds: float, variant: int) -> np.ndarray:
    n = _samples(seconds)
    buf = np.zeros(n)
    if variant == 0:
        note = _frog_note(
            rng, 0.50,
            [(0.0, 86.0), (0.22, 104.0), (0.50, 128.0), (0.76, 114.0), (1.0, 88.0)],
            [(0.0, 0.0), (0.05, 0.55), (0.18, 0.95), (0.50, 0.92), (0.74, 0.66),
             (0.90, 0.30), (1.0, 0.0)],
            [(0.0, 46.0), (0.30, 38.0), (0.70, 49.0), (1.0, 32.0)],
            [(560.0, 95.0, 1.0), (1240.0, 130.0, 0.62), (2650.0, 190.0, 0.28),
             (3500.0, 240.0, 0.12)], pulse_depth=0.48, breath_gain=0.05,
            source_tilt=0.32)
        _place_linear(buf, _samples(0.025), note, 1.0)
    elif variant == 1:
        note1 = _frog_note(
            rng, 0.36,
            [(0.0, 88.0), (0.25, 105.0), (0.55, 133.0), (0.80, 145.0), (1.0, 134.0)],
            [(0.0, 0.0), (0.06, 0.55), (0.22, 0.95), (0.55, 0.90), (0.80, 0.62),
             (0.94, 0.25), (1.0, 0.0)],
            [(0.0, 56.0), (0.40, 48.0), (1.0, 38.0)],
            [(620.0, 110.0, 0.95), (1240.0, 140.0, 0.55), (2550.0, 200.0, 0.22)],
            pulse_depth=0.42, breath_gain=0.05)
        note2 = _frog_note(
            rng, 0.34,
            [(0.0, 134.0), (0.20, 125.0), (0.55, 104.0), (0.85, 88.0), (1.0, 80.0)],
            [(0.0, 0.0), (0.05, 0.60), (0.20, 0.95), (0.50, 0.86), (0.80, 0.48),
             (1.0, 0.0)],
            [(0.0, 42.0), (0.50, 36.0), (1.0, 29.0)],
            [(520.0, 100.0, 0.95), (1080.0, 130.0, 0.50), (2350.0, 190.0, 0.20)],
            pulse_depth=0.46, breath_gain=0.05)
        _place_linear(buf, _samples(0.025), note1, 0.95)
        _place_linear(buf, _samples(0.410), note2, 1.0)
    else:
        bases = [120.0, 114.0, 108.0, 100.0]
        gains = [0.90, 1.0, 0.88, 0.68]
        for k, (base, gain) in enumerate(zip(bases, gains)):
            note = _frog_note(
                rng, 0.26,
                [(0.0, base * 0.88), (0.30, base * 1.18), (0.70, base * 1.04),
                 (1.0, base * 0.82)],
                [(0.0, 0.0), (0.06, 0.60), (0.20, 1.0), (0.55, 0.86),
                 (0.82, 0.45), (1.0, 0.0)],
                [(0.0, 56.0 - 3.0 * k), (0.5, 45.0 - 2.0 * k), (1.0, 34.0 - 2.0 * k)],
                [(420.0, 90.0, 0.95), (820.0, 120.0, 0.58), (2050.0, 180.0, 0.20)],
                pulse_depth=0.50, breath_gain=0.055, source_tilt=0.78)
            _place_linear(buf, _samples(0.025 + k * 0.300), note, gain)
    buf = _fade_edges(buf, 0.004, 0.016)
    return _level_event(buf, -20.0, -4.0, 0.004, 0.012)


# ---------------------------------------------------------------------------
# Build dispatch, provenance and documentation
# ---------------------------------------------------------------------------

LOOP_BUILDERS: dict[str, Callable[[np.random.Generator, float], np.ndarray]] = {
    "rain": synth_rain, "glass": synth_glass, "city": synth_city, "wave": synth_wave,
    "wind": synth_wind, "sand": synth_sand, "stream": synth_stream,
    "leaves": synth_leaves, "bamboo": synth_bamboo, "fire": synth_fire,
    "room": synth_room, "cafe": synth_cafe, "train": synth_train,
    "carriage": synth_carriage, "insect": synth_insect, "lake": synth_lake,
    "snow": synth_snow, "pine": synth_pine, "blizzard": synth_blizzard,
}

EVENT_BUILDERS: dict[str, Callable[[np.random.Generator, float, int], np.ndarray]] = {
    "thunder": synth_thunder, "gull": synth_gull, "bird": synth_bird,
    "crackle": synth_crackle, "page": synth_page, "cup": synth_cup,
    "keys": synth_keys, "tunnel": synth_tunnel, "frog": synth_frog,
}

assert set(LOOP_BUILDERS) == {s["id"] for s in SPECS if s["kind"] == "loop"}
assert set(EVENT_BUILDERS) == {s["id"] for s in SPECS if s["kind"] == "events"}
assert len(SPECS) == 28 and len(LOOP_BUILDERS) == 19 and len(EVENT_BUILDERS) == 9


def _read_back(path: Path) -> tuple[np.ndarray, dict]:
    info = sf.info(str(path))
    y, sr = sf.read(str(path), dtype="float64", always_2d=False)
    if sr != SR or y.ndim != 1:
        raise ValueError(f"{path}: expected mono {SR} Hz, got sr={sr}, ndim={y.ndim}")
    if info.format != "OGG" or info.subtype != "VORBIS" or info.channels != 1:
        raise ValueError(f"{path}: expected mono OGG/VORBIS, got {info.format}/{info.subtype}/{info.channels}")
    if not np.all(np.isfinite(y)):
        raise ValueError(f"{path}: non-finite samples")
    return y, {"frames": int(info.frames), "samplerate": int(info.samplerate)}


def _check_decoded(entry: dict, expected_seconds: float | None, kind: str,
                   allowed_loop_range: tuple[float, float] = (45.0, 60.0)) -> None:
    if entry["sample_rate"] != SR or entry["channels"] != 1 or not entry["finite"]:
        raise ValueError(f"bad decoded layout for {entry['path']}")
    if entry["frames"] < 1:
        raise ValueError(f"empty decoded file: {entry['path']}")
    if abs(entry["dc_offset"]) > 5e-4:
        raise ValueError(f"DC too high for {entry['path']}: {entry['dc_offset']}")
    if kind == "loop":
        if not (allowed_loop_range[0] <= entry["duration_s"] <= allowed_loop_range[1]):
            raise ValueError(f"loop outside 45..60 s: {entry['path']} {entry['duration_s']}")
        if not (-22.0 <= entry["rms_dbfs"] <= -17.0):
            raise ValueError(f"loop RMS outside -22..-17 dBFS: {entry['path']} {entry['rms_dbfs']}")
        if entry["peak_dbfs"] > -3.0:
            raise ValueError(f"loop peak above -3 dBFS: {entry['path']} {entry['peak_dbfs']}")
        ratio = entry["seam_jump_over_adjacent_rms"]
        if not np.isfinite(ratio) or ratio > 4.0:
            raise ValueError(f"loop seam too abrupt: {entry['path']} ratio={ratio}")
    else:
        if entry["rms_dbfs"] < -50.0:
            raise ValueError(f"event is effectively silent: {entry['path']}")
        if entry["peak_dbfs"] > -3.0:
            raise ValueError(f"event peak above -3 dBFS: {entry['path']} {entry['peak_dbfs']}")
        if expected_seconds is not None and abs(entry["duration_s"] - expected_seconds) > 0.0005:
            raise ValueError(f"event length mismatch: {entry['path']} {entry['duration_s']} != {expected_seconds}")
    if expected_seconds is not None and kind == "loop":
        if abs(entry["duration_s"] - expected_seconds) > 0.0005:
            raise ValueError(f"loop length mismatch: {entry['path']} {entry['duration_s']} != {expected_seconds}")


def build_all() -> dict:
    AMBIENT_DIR.mkdir(parents=True, exist_ok=True)
    SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    sources_out: list[dict] = []
    total_bytes = 0
    for spec in SPECS:
        sid = spec["id"]
        kind = spec["kind"]
        base_seed = int(spec["seed"])
        files_out: list[dict] = []
        if kind == "loop":
            sec = float(spec["seconds"])
            rng = np.random.default_rng(base_seed)
            x = LOOP_BUILDERS[sid](rng, sec)
            if x.size != _samples(sec):
                raise ValueError(f"{sid}: builder returned wrong loop length")
            path = SOURCES_DIR / sid / "loop.ogg"
            _write_ogg(path, x)
            y, info = _read_back(path)
            entry = _analyze_file(path, "loop")
            entry["seed"] = base_seed
            _check_decoded(entry, sec, "loop")
            files_out.append(entry)
            total_bytes += entry["bytes"]
        else:
            seconds_list = tuple(float(v) for v in spec["seconds"])
            if len(seconds_list) < 3:
                raise ValueError(f"{sid}: need at least three variants")
            for i, sec in enumerate(seconds_list):
                vseed = base_seed + 1009 * i
                rng = np.random.default_rng(vseed)
                x = EVENT_BUILDERS[sid](rng, sec, i)
                if x.size != _samples(sec):
                    raise ValueError(f"{sid}[{i}]: builder returned wrong event length")
                if not np.isfinite(x).all():
                    raise ValueError(f"{sid}[{i}]: builder returned non-finite samples")
                if abs(float(x[0])) > 1e-10 or abs(float(x[-1])) > 1e-10:
                    raise ValueError(f"{sid}[{i}]: event edges were not faded to zero")
                path = SOURCES_DIR / sid / f"event_{i + 1:02d}.ogg"
                _write_ogg(path, x)
                entry = _analyze_file(path, "events")
                entry["variant"] = i + 1
                entry["seed"] = vseed
                lo, hi = EVENT_DURATION_GUIDE[sid]
                if not (lo <= sec <= hi):
                    raise ValueError(f"{sid}[{i}]: configured duration {sec} outside {lo}..{hi}")
                _check_decoded(entry, sec, "events")
                files_out.append(entry)
                total_bytes += entry["bytes"]
        sources_out.append({
            "id": sid,
            "name": spec["name"],
            "kind": kind,
            "acquisition": "original-synthesis",
            "author": AUTHOR,
            "license": LICENSE,
            "generator": "scripts/generate_ambient_sources.py",
            "recipe_version": RECIPE_VERSION,
            "recipe_id": spec["recipe_id"],
            "seed": base_seed,
            "variant_seed_rule": "loop uses seed; event variant i (0-based) uses seed + 1009*i",
            "recipe": spec["recipe"],
            "files": files_out,
        })

    loop_entries = [f for s in sources_out for f in s["files"] if s["kind"] == "loop"]
    event_entries = [f for s in sources_out for f in s["files"] if s["kind"] == "events"]
    max_seam = max(loop_entries, key=lambda f: f["seam_jump_over_adjacent_rms"])
    manifest = {
        "schema": 1,
        "title": "Merodita 4.6.0 Ambitus ambient sources",
        "acquisition": "original-synthesis",
        "author": AUTHOR,
        "license": LICENSE,
        "source_list": "声源清单.csv (31 named sources)",
        "generated_by": {
            "script": "scripts/generate_ambient_sources.py",
            "recipe_version": RECIPE_VERSION,
            "command": "D:\\SonnetAudio\\.venv\\Scripts\\python.exe scripts\\generate_ambient_sources.py",
            "dependencies": {
                "python": sys.version.split()[0],
                "numpy": np.__version__,
                "scipy": __import__("scipy").__version__,
                "soundfile": sf.__version__,
                "libsndfile": sf.__libsndfile_version__,
            },
            "ogg_compression_level": COMPRESSION_LEVEL,
            "ogg_serial": "sha256('merodita-ambient-460:' + relative_path), first 4 bytes, page CRC recomputed",
            "determinism": "fixed PCG64 seeds; no clocks, locale, network or external input at generation time",
        },
        "counts": {
            "named_sources": 31,
            "synthesized_sources": 28,
            "loop_sources": 19,
            "event_sources": 9,
            "event_variants": 27,
            "audio_files": 46,
            "runtime_procedural_noise": 3,
        },
        "calibration": {
            "loop_duration_s": [45, 60],
            "loop_rms_dbfs": [-22.0, -17.0],
            "loop_peak_dbfs_max": -3.0,
            "event_peak_dbfs_max": -3.0,
            "event_rms_target_dbfs": EVENT_RMS_TARGET_DB,
            "preencode_peak_ceiling_dbfs": EVENT_PEAK_CEILING_DB,
            "seam_threshold_seam_over_adjacent_rms": 4.0,
            "measurement": "decoded float64 samples from the delivered OGG files; RMS is full-band; dBFS = 20*log10(amplitude)",
        },
        "verification_summary": {
            "total_audio_bytes": total_bytes,
            "loop_rms_dbfs_min": min(f["rms_dbfs"] for f in loop_entries),
            "loop_rms_dbfs_max": max(f["rms_dbfs"] for f in loop_entries),
            "loop_peak_dbfs_max": max(f["peak_dbfs"] for f in loop_entries),
            "event_peak_dbfs_max": max(f["peak_dbfs"] for f in event_entries),
            "event_rms_dbfs_range": [min(f["rms_dbfs"] for f in event_entries),
                                      max(f["rms_dbfs"] for f in event_entries)],
            "max_loop_seam_over_adjacent_rms": max_seam["seam_jump_over_adjacent_rms"],
            "max_loop_seam_path": max_seam["path"],
        },
        "sources": sources_out,
        "runtime_procedural_noise": [
            {
                "id": item["id"], "name": item["name"], "kind": "procedural",
                "acquisition": "procedural-runtime", "author": AUTHOR, "license": LICENSE,
                "files": [], "note": item["note"],
            }
            for item in RUNTIME_PROCEDURAL
        ],
    }
    return manifest


def _short_recipe(text: str, limit: int = 105) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def render_docs(manifest: dict) -> str:
    sources = manifest["sources"]
    loops = [s for s in sources if s["kind"] == "loop"]
    events = [s for s in sources if s["kind"] == "events"]
    loop_files = [f for s in loops for f in s["files"]]
    event_files = [f for s in events for f in s["files"]]
    vs = manifest["verification_summary"]
    deps = manifest["generated_by"]["dependencies"]
    lines: list[str] = []
    a = lines.append

    a("# Ambient sound sources — Merodita 4.6.0 Ambitus")
    a("")
    a("This directory documents the 31 named ambient sources in the supplied")
    a("`声源清单.csv`: **28 original algorithmic synthesis sources delivered as files, plus")
    a("3 runtime procedural noises (white, pink and brown)**. The packaged contribution")
    a("contains **19 seamless continuous loops**, **9 random-event sources with 3 distinct")
    a("variants each (27 event files)**, and therefore **46 OGG Vorbis mono 48 kHz audio files**")
    a("under `merodita/assets/ambient/sources/`.")
    a("")
    a("## Honest scope and provenance")
    a("")
    a("- Every packaged sound is **original algorithmic synthesis made for Merodita 4.6.0 Ambitus**.")
    a("  These are **not field recordings**; they are not recordings of real rain, gulls, cafés,")
    a("  room tone, trains or any other environment.")
    a("- **No third-party samples, recordings, loops, soundfonts, speech corpora or downloaded")
    a("  material were used.** The generator reads no input audio at all. It uses only the")
    a("  project's existing numpy, scipy and soundfile dependencies and fixed pseudo-random seeds.")
    a("- The generator is `scripts/generate_ambient_sources.py`; its recipe version is")
    a(f"  `{manifest['generated_by']['recipe_version']}`. Each source's seed and recipe are recorded in")
    a("  `SOURCES.json` and summarized in the tables below.")
    a("- Outputs are dedicated to the public domain under **CC0-1.0**. This contribution does not")
    a("  alter any existing project licence file.")
    a("- **No human listening test, listening panel, perceptual validation, ASR test or field")
    a("  comparison was performed.** The evidence here is synthesis provenance plus numerical")
    a("  verification of the decoded files. Descriptions such as 'glassy', 'rolling' or")
    a("  'unintelligible' are design intent, not measured perceptual claims.")
    a("")
    a("## What is packaged")
    a("")
    a("| Group | IDs | Files | Duration / variant rule |")
    a("| --- | ---: | ---: | --- |")
    a("| Continuous loops (circular synthesis) | 19 | 19 × `loop.ogg` | 46–56 s per loop (contract 45–60 s) |")
    a("| Random-event families | 9 | 9 × 3 × `event_0N.ogg` | 3 variants per ID; durations in the per-ID guide below |")
    a("| **Synthesized total** | **28** | **46** | |")
    a("| Runtime procedural noise | 3 | 0 | white / pink / brown, generated by the runtime, not files |")
    a("| **All named sources** | **31** | **46** | |")
    a("")
    a("Full names and asset kinds are in the inventory table below. `SOURCES.json` is the")
    a("machine-readable authority for provenance, seeds, checksums and measurements.")
    a("")
    a("### Runtime procedural noise — documented, intentionally not files")
    a("")
    a("| ID | Name | Kind | Packaged files | Purpose |")
    a("| --- | --- | --- | --- | --- |")
    a("| white | 白噪声 | procedural | none | white noise generated procedurally at runtime |")
    a("| pink | 粉噪声 | procedural | none | 1/f-style pink noise generated procedurally at runtime |")
    a("| brown | 棕噪声 | procedural | none | 1/f²-style brown noise generated procedurally at runtime |")
    a("")
    a("White, pink and brown are **not** under `sources/` and are **not** entries in the 28")
    a("synthesized `sources` list in `SOURCES.json` (they are listed separately under")
    a("`runtime_procedural_noise`). Their runtime generators and cross-block state belong to")
    a("the playback code, not this asset contribution. No file was created for them.")
    a("")
    a("## Generation and determinism")
    a("")
    a("```powershell")
    a("D:\\SonnetAudio\\.venv\\Scripts\\python.exe scripts\\generate_ambient_sources.py")
    a("```")
    a("")
    a("Fixed PCG64 seeds (128-bit-safe legacy integer seeds are passed directly to")
    a("`numpy.random.default_rng`) make the PCM deterministic. A loop uses its source `seed`;")
    a("event variant `i` (zero-based) uses `seed + 1009*i`. Seeds, durations and recipes are")
    a("stored in `SOURCES.json`. The 50,000-series-like seed values are constants in the script,")
    a("not timestamps. Nothing is downloaded and no external audio is read.")
    a("")
    a("Loop construction is circular before encoding: FFT-shaped noise has zero DC and no")
    a("one-shot filter warm-up; envelopes are built from wrapped asymmetric lobes or periodic")
    a("smooth noise; drops/grains/clacks/creaks are added with wrapped sample indices; reverb")
    a("for the café uses circular convolution. No loop is cut from a longer take and no loop")
    a("relies on a playback crossfade. The loop file's last sample is intended to be followed")
    a("directly by its first sample.")
    a("")
    a("OGG Vorbis is lossy. libsndfile otherwise chooses a random Ogg stream serial on every")
    a("run, so after chunked encoding the generator replaces the serial with a fixed")
    a("sha256-derived value and recomputes the standard Ogg page CRC. Vorbis packets are not")
    a("modified by that step. Byte-for-byte reproducibility was checked with the pinned")
    a(f"environment below; other encoder/library versions may produce different Vorbis bytes.")
    a("")
    a("| Tool | Version used here |")
    a("| --- | --- |")
    for key in ("python", "numpy", "scipy", "soundfile", "libsndfile"):
        a(f"| {key} | {deps[key]} |")
    a(f"| libsndfile Vorbis quality (`compression_level`) | {manifest['generated_by']['ogg_compression_level']} |")
    a("")
    a("## Calibration and measurement (decoded deliverables)")
    a("")
    a("All figures below were measured **after OGG Vorbis encoding by decoding the delivered")
    a("file to float64**. RMS is plain full-band RMS, not integrated LUFS and not a perceptual")
    a("loudness rating. dBFS is `20*log10(amplitude)`, RMS is root-mean-square, peak is maximum")
    a("absolute sample. OGG files are mono, 48,000 Hz, Vorbis in an OGG container.")
    a("")
    a("| Contract item | Bound used by generator + test |")
    a("| --- | --- |")
    a("| Loop length | 45–60 s inclusive (files are 46–56 s) |")
    a("| Loop RMS | −22.0 to −17.0 dBFS inclusive |")
    a("| Loop sample peak | ≤ −3.0 dBFS |")
    a("| Event sample peak | ≤ −3.0 dBFS |")
    a("| Event non-silence | decoded RMS > −50 dBFS |")
    a("| DC | abs(mean) ≤ 0.0005 (500 µFS) |")
    a("| Finiteness / clipping | all samples finite; absolute samples < 1 after decode |")
    a("| Loop seam | `abs(x[0]-x[-1]) ≤ 4.0 * RMS(diff([x… , x[0]]))` |")
    a("")
    a("Loop pre-encode leveling uses source-specific targets from −21.4 to −19.0 dBFS (room and")
    a("snow are quietest; wave/fire/train/carriage/blizzard are fuller) and a pre-encode peak")
    a("ceiling of −4.0 dBFS to leave mux/encode margin. If an otherwise noise-like loop would")
    a("exceed that ceiling, a minimal memoryless tanh peak compressor is used; otherwise the")
    a("signal is only scaled/DC-removed. Events are DC-removed, RMS-normalized toward −20 dBFS,")
    a("then **peak-capped by scaling only** to the −4.0 dBFS pre-encode ceiling; quiet/transient")
    a("events are therefore allowed to land below −20 dBFS RMS. All events have zeroed edges.")
    a("")
    a(f"Measured ranges across all **{len(loop_files)}** loops: RMS")
    a(f"**{vs['loop_rms_dbfs_min']:.2f} … {vs['loop_rms_dbfs_max']:.2f} dBFS**, maximum peak")
    a(f"**{vs['loop_peak_dbfs_max']:.2f} dBFS**. Across all **{len(event_files)}** event files:")
    a(f"maximum peak **{vs['event_peak_dbfs_max']:.2f} dBFS**, RMS range")
    a(f"**{vs['event_rms_dbfs_range'][0]:.2f} … {vs['event_rms_dbfs_range'][1]:.2f} dBFS**.")
    a(f"Total audio payload: **{vs['total_audio_bytes']:,} bytes**")
    a(f"({vs['total_audio_bytes'] / (1024 * 1024):.2f} MiB).")
    a("")
    a("### Seam continuity test")
    a("")
    a("For every decoded loop let `d = RMS(diff(concat(x, x[0])))`, i.e. RMS of every adjacent")
    a("sample difference **including the wrap-around pair**. The seam jump is")
    a("`J = abs(x[0] - x[-1])`; the reported ratio is `J / d`. This compares the boundary step")
    a("with the loop's normal first-difference scale. It is a numerical guard, not a proof of")
    a("perceptual seamlessness; Vorbis is lossy, so its decoded seam jump is not exactly zero.")
    a("")
    a(f"The largest decoded ratio is **{vs['max_loop_seam_over_adjacent_rms']:.3f}** for")
    a(f"`{vs['max_loop_seam_path']}`; the generator refuses any loop above **4.0**. The same")
    a("measurement is recorded for every loop in `SOURCES.json`.")
    a("")
    a("## Verification")
    a("")
    a("The optional companion test is `tests/test_ambient_sources.py`. It re-reads every file and")
    a("checks the 28-ID set (and absence of white/pink/brown files), 48 kHz mono OGG/Vorbis,")
    a("counts and ≥3 event variants, event-duration guide, lengths, finiteness, DC, RMS/peak")
    a("bounds, non-silence, unique variant checksums and variant distinctness, every provenance")
    a("sha256, metadata/measurement agreement, loop seam ratios, provenance schema and docs")
    a("completeness. Run from the repository root:")
    a("")
    a("```powershell")
    a("$env:PYTHONDONTWRITEBYTECODE = '1'")
    a("D:\\SonnetAudio\\.venv\\Scripts\\python.exe -m pytest tests\\test_ambient_sources.py -q -p no:cacheprovider")
    a("```")
    a("")
    a("`-p no:cacheprovider` and `PYTHONDONTWRITEBYTECODE=1` keep pytest from touching repository")
    a("cache files unrelated to this asset contribution.")
    a("")
    a("## Limitations")
    a("")
    a("- These are stylized synthetic soundscapes, not recordings. Real-world detail (species,")
    a("  rooms, weather, language, machinery) is deliberately abstracted; listeners may hear")
    a("  the synthesis methods.")
    a("- The café ID is **language-free synthetic vowel babble**: harmonic buzzy sources through")
    a("  randomized formant filters, with no text or lexical model and diffuse reverb. No ASR")
    a("  intelligibility test or listening test was run, so 'unintelligible' is design intent.")
    a("- Numerical RMS/peak bounds are not a perceptual mix; mono files cannot convey spatial")
    a("  width; RMS is not LUFS; OGG Vorbis is lossy and its decoded output differs slightly from")
    a("  the pre-encode signal (including a small non-zero seam step).")
    a("- The tests cannot prove that a sound is aesthetically convincing or that every listener")
    a("  finds the three event variants timbrally distinct. No human listening was claimed.")
    a("- `.ogg` bytes are reproducible in this pinned environment; Vorbis encoder versions may")
    a("  change compressed bytes. Seeds alone fully define the signal-building code path.")
    a("- Runtime white/pink/brown noise and all playback/runtime integration are out of scope")
    a("  for this contribution and intentionally have no files here.")
    a("")
    a("## Source inventory by ID (31 named sources)")
    a("")
    a("The first 28 rows are the synthesized files. The last three are the runtime procedural")
    a("noises from the same input list. `loop` = one seamless file; `events` = three variants;")
    a("`procedural` = runtime-only, no file. Full non-truncated recipe text is in `SOURCES.json`.")
    a("")
    a("| ID | Name | Kind | Packaged files | Duration / variant lengths (s) | Character / synthesis approach |")
    a("| --- | --- | --- | --- | --- | --- |")
    for s in sources:
        fs = s["files"]
        if s["kind"] == "loop":
            dur = f"{fs[0]['duration_s']:.3f}"
            nfile = "1 × `loop.ogg`"
        else:
            dur = ", ".join(f"{f['duration_s']:.2f}" for f in fs)
            nfile = "3 × `event_0N.ogg`"
        a(f"| `{s['id']}` | {s['name']} | {s['kind']} | {nfile} | {dur} | {_short_recipe(s['recipe'])} |")
    for r in manifest["runtime_procedural_noise"]:
        a(f"| `{r['id']}` | {r['name']} | procedural | none (runtime only) | — | {_short_recipe(r['note'])} |")
    a("")
    a("### Event duration guide (measured per variant)")
    a("")
    a("| ID | Contract duration guide (s) | Delivered variant durations (s) |")
    a("| --- | --- | --- |")
    for s in events:
        lo, hi = EVENT_DURATION_GUIDE[s["id"]]
        a(f"| `{s['id']}` | {lo:g}–{hi:g} | "
          + ", ".join(f"{f['duration_s']:.3f}" for f in s["files"]) + " |")
    a("")
    a("## Measured loop table")
    a("")
    a("| ID | Frames | Duration (s) | RMS (dBFS) | Peak (dBFS) | Seam jump (abs) | Seam / adjacent-diff RMS | Bytes |")
    a("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for f in loop_files:
        a(f"| `{f['path']}` | {f['frames']} | {f['duration_s']:.3f} | {f['rms_dbfs']:.2f} | "
          f"{f['peak_dbfs']:.2f} | {f['seam_jump']:.6f} | {f['seam_jump_over_adjacent_rms']:.3f} | {f['bytes']:,} |")
    a("")
    a("## Measured event table")
    a("")
    a("Every family has three distinct files and SHA-256 values. `RMS` is reported for context:")
    a("event RMS is not constrained to the loop range and may be much lower after peak-capping.")
    a("")
    a("| File (relative to `merodita/assets/ambient/`) | Variant | Frames | Duration (s) | RMS (dBFS) | Peak (dBFS) | Bytes |")
    a("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for f in event_files:
        a(f"| `{f['path']}` | {f['variant']} | {f['frames']} | {f['duration_s']:.3f} | "
          f"{f['rms_dbfs']:.2f} | {f['peak_dbfs']:.2f} | {f['bytes']:,} |")
    a("")
    a("## `SOURCES.json` field guide")
    a("")
    a("- Top level: schema, acquisition, author, licence, generated-by tool versions and")
    a("  determinism notes, counts, calibration bounds, verification summary, `sources` (28),")
    a("  and a separate `runtime_procedural_noise` list (3).")
    a("- Each `sources[]` entry: `id`, `name`, `kind` (`loop` or `events`), `acquisition`")
    a("  (`original-synthesis`), `author`, `license` (`CC0-1.0`), `generator` (script path),")
    a("  `recipe_version`, `recipe_id`, `recipe`, base `seed`, `variant_seed_rule`, and `files`.")
    a("- Each `files[]` entry: `path` **relative to `merodita/assets/ambient/`** (for example")
    a("  `sources/rain/loop.ogg`), full `sha256`, `sample_rate`, `channels`, `frames`,")
    a("  `duration_s`, `rms_dbfs`, `peak_dbfs`, `dc_offset`, `finite`, byte size, container/codec,")
    a("  and its effective `seed`; event entries also carry `variant`. Loop entries add")
    a("  `seam_jump`, `adjacent_diff_rms`, `seam_jump_over_adjacent_rms` and")
    a("  `local_adjacent_diff_rms`.")
    a("")
    a("The JSON is generated from the **decoded** files, so its hashes, durations, RMS and")
    a("peaks describe exactly the bytes in the tree alongside it. The manifest was written")
    a("without a timestamp so re-running the pinned generator reproduces the same file.")
    a("")
    return "\n".join(lines)


def main() -> int:
    manifest = build_all()
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8", newline="\n")
    DOC_PATH.parent.mkdir(parents=True, exist_ok=True)
    DOC_PATH.write_text(render_docs(manifest), encoding="utf-8", newline="\n")
    counts = manifest["counts"]
    vs = manifest["verification_summary"]
    print(f"Synthesized {counts['synthesized_sources']} sources / {counts['audio_files']} files "
          f"({counts['loop_sources']} loops + {counts['event_variants']} event variants).")
    print(f"Total audio bytes: {vs['total_audio_bytes']:,} "
          f"({vs['total_audio_bytes'] / (1024 * 1024):.2f} MiB).")
    print(f"Loop RMS range: {vs['loop_rms_dbfs_min']:.2f} .. {vs['loop_rms_dbfs_max']:.2f} dBFS; "
          f"max loop peak: {vs['loop_peak_dbfs_max']:.2f} dBFS; "
          f"max event peak: {vs['event_peak_dbfs_max']:.2f} dBFS.")
    print(f"Max seam/adjacent-RMS ratio: {vs['max_loop_seam_over_adjacent_rms']:.3f} "
          f"({vs['max_loop_seam_path']}).")
    print(f"Wrote {MANIFEST_PATH.relative_to(ROOT)} and {DOC_PATH.relative_to(ROOT)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
