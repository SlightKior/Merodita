"""手动 16 段参数均衡器：设置模型、JSON 持久化和 IIR 处理。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PySide6.QtCore import QSettings

BAND_COUNT = 16
DEFAULT_FREQUENCIES = (
    20.0,
    31.5,
    50.0,
    80.0,
    125.0,
    200.0,
    315.0,
    500.0,
    800.0,
    1250.0,
    2000.0,
    3150.0,
    5000.0,
    8000.0,
    12500.0,
    20000.0,
)
FILTER_TYPES = (
    ("peak", "峰值"),
    ("low_shelf", "低架"),
    ("high_shelf", "高架"),
    ("low_pass", "低通"),
    ("high_pass", "高通"),
    ("notch", "陷波"),
    ("band_pass", "带通"),
    ("bypass", "关闭"),
)
FILTER_TYPE_IDS = tuple(item[0] for item in FILTER_TYPES)
FILTER_TYPE_LABELS = dict(FILTER_TYPES)
GAIN_MIN_DB = -18.0
GAIN_MAX_DB = 18.0
Q_MIN = 0.1
Q_MAX = 10.0
PREAMP_MIN_DB = -24.0
PREAMP_MAX_DB = 24.0


@dataclass(frozen=True)
class PeqBand:
    frequency_hz: float
    gain_db: float = 0.0
    q: float = 1.0
    filter_type: str = "peak"


@dataclass(frozen=True)
class ManualEq:
    enabled: bool = True
    preamp_db: float = 0.0
    bands: tuple[PeqBand, ...] = field(default_factory=tuple)

    def cache_key(self) -> tuple:
        return (
            bool(self.enabled),
            round(float(self.preamp_db), 4),
            tuple(
                (
                    round(float(band.frequency_hz), 4),
                    round(float(band.gain_db), 4),
                    round(float(band.q), 4),
                    str(band.filter_type),
                )
                for band in self.bands
            ),
        )


def default_manual_eq() -> ManualEq:
    return ManualEq(
        enabled=True,
        preamp_db=0.0,
        bands=tuple(PeqBand(frequency_hz=hz) for hz in DEFAULT_FREQUENCIES),
    )


def _clamp(value: float, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def manual_eq_to_dict(eq: ManualEq) -> dict:
    return {
        "enabled": bool(eq.enabled),
        "preamp_db": float(eq.preamp_db),
        "bands": [
            {
                "frequency_hz": float(band.frequency_hz),
                "gain_db": float(band.gain_db),
                "q": float(band.q),
                "filter_type": str(band.filter_type),
            }
            for band in eq.bands
        ],
    }


def manual_eq_from_dict(raw: object) -> ManualEq:
    default = default_manual_eq()
    if not isinstance(raw, dict):
        return default
    bands_raw = raw.get("bands")
    bands: list[PeqBand] = []
    if isinstance(bands_raw, list):
        for index, band_raw in enumerate(bands_raw[:BAND_COUNT]):
            if not isinstance(band_raw, dict):
                continue
            frequency = _clamp(
                band_raw.get("frequency_hz", DEFAULT_FREQUENCIES[index]),
                10.0,
                22000.0,
                DEFAULT_FREQUENCIES[index],
            )
            filter_type = str(band_raw.get("filter_type", "peak"))
            if filter_type not in FILTER_TYPE_IDS:
                filter_type = "peak"
            bands.append(
                PeqBand(
                    frequency_hz=frequency,
                    gain_db=_clamp(band_raw.get("gain_db", 0.0), GAIN_MIN_DB, GAIN_MAX_DB, 0.0),
                    q=_clamp(band_raw.get("q", 1.0), Q_MIN, Q_MAX, 1.0),
                    filter_type=filter_type,
                )
            )
    while len(bands) < BAND_COUNT:
        index = len(bands)
        bands.append(PeqBand(frequency_hz=DEFAULT_FREQUENCIES[index]))
    return ManualEq(
        enabled=bool(raw.get("enabled", True)),
        preamp_db=_clamp(raw.get("preamp_db", 0.0), PREAMP_MIN_DB, PREAMP_MAX_DB, 0.0),
        bands=tuple(bands[:BAND_COUNT]),
    )


def load_manual_eq(settings_path: Path | str) -> ManualEq:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    raw = settings.value("audio/manual_eq", "")
    if not raw:
        return default_manual_eq()
    try:
        return manual_eq_from_dict(json.loads(str(raw)))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default_manual_eq()


def save_manual_eq(settings_path: Path | str, eq: ManualEq) -> None:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    settings.setValue("audio/manual_eq", json.dumps(manual_eq_to_dict(eq), ensure_ascii=False))
    settings.sync()


def manual_eq_active(eq: ManualEq) -> bool:
    if not eq.enabled:
        return False
    if abs(eq.preamp_db) > 1e-9:
        return True
    for band in eq.bands:
        if band.filter_type in {"bypass"}:
            continue
        if band.filter_type in {"peak", "low_shelf", "high_shelf"} and abs(band.gain_db) < 1e-9:
            continue
        return True
    return False


def _biquad_coefficients(band: PeqBand, sample_rate: int) -> tuple[float, ...] | None:
    kind = band.filter_type
    if kind == "bypass":
        return None
    frequency = min(max(float(band.frequency_hz), 1.0), sample_rate * 0.49)
    w0 = 2.0 * math.pi * frequency / sample_rate
    cosW = math.cos(w0)
    sinW = math.sin(w0)
    q = max(Q_MIN, min(Q_MAX, float(band.q)))
    alpha = sinW / (2.0 * q)
    gain = max(GAIN_MIN_DB, min(GAIN_MAX_DB, float(band.gain_db)))
    a = 10.0 ** (gain / 40.0)
    if kind == "peak":
        b0 = 1.0 + alpha * a
        b1 = -2.0 * cosW
        b2 = 1.0 - alpha * a
        a0 = 1.0 + alpha / a
        a1 = -2.0 * cosW
        a2 = 1.0 - alpha / a
    elif kind == "low_shelf":
        root = math.sqrt(a)
        b0 = a * ((a + 1.0) - (a - 1.0) * cosW + 2.0 * root * alpha)
        b1 = 2.0 * a * ((a - 1.0) - (a + 1.0) * cosW)
        b2 = a * ((a + 1.0) - (a - 1.0) * cosW - 2.0 * root * alpha)
        a0 = (a + 1.0) + (a - 1.0) * cosW + 2.0 * root * alpha
        a1 = -2.0 * ((a - 1.0) + (a + 1.0) * cosW)
        a2 = (a + 1.0) + (a - 1.0) * cosW - 2.0 * root * alpha
    elif kind == "high_shelf":
        root = math.sqrt(a)
        b0 = a * ((a + 1.0) + (a - 1.0) * cosW + 2.0 * root * alpha)
        b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cosW)
        b2 = a * ((a + 1.0) + (a - 1.0) * cosW - 2.0 * root * alpha)
        a0 = (a + 1.0) - (a - 1.0) * cosW + 2.0 * root * alpha
        a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cosW)
        a2 = (a + 1.0) - (a - 1.0) * cosW - 2.0 * root * alpha
    elif kind == "low_pass":
        b0 = (1.0 - cosW) / 2.0
        b1 = 1.0 - cosW
        b2 = (1.0 - cosW) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cosW
        a2 = 1.0 - alpha
    elif kind == "high_pass":
        b0 = (1.0 + cosW) / 2.0
        b1 = -(1.0 + cosW)
        b2 = (1.0 + cosW) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cosW
        a2 = 1.0 - alpha
    elif kind == "notch":
        b0 = 1.0
        b1 = -2.0 * cosW
        b2 = 1.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cosW
        a2 = 1.0 - alpha
    elif kind == "band_pass":
        b0 = alpha
        b1 = 0.0
        b2 = -alpha
        a0 = 1.0 + alpha
        a1 = -2.0 * cosW
        a2 = 1.0 - alpha
    else:
        return None
    return (b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)


def peq_sos(eq: ManualEq, sample_rate: int) -> np.ndarray:
    sections = []
    if eq.enabled:
        for band in eq.bands:
            coefficients = _biquad_coefficients(band, sample_rate)
            if coefficients is not None:
                sections.append(coefficients)
    if not sections:
        return np.empty((0, 6), dtype=np.float64)
    return np.asarray(sections, dtype=np.float64)


def apply_manual_eq(audio: np.ndarray, eq: ManualEq | None, sample_rate: int) -> np.ndarray:
    if eq is None or not manual_eq_active(eq):
        return audio
    from scipy.signal import sosfilt

    sections = peq_sos(eq, sample_rate)
    result = np.asarray(audio, dtype=np.float64)
    if sections.shape[0]:
        result = sosfilt(sections, result, axis=0)
    if abs(eq.preamp_db) > 1e-9 and eq.enabled:
        result = result * (10.0 ** (eq.preamp_db / 20.0))
    return result.astype(np.float32, copy=False)
