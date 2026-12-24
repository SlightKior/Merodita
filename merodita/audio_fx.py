"""播放链路末端的交叉馈送、声道平衡与左右耳微调。"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from PySide6.QtCore import QSettings

CROSSFEED_PRESETS = (
    ("off", "关闭"),
    ("light", "轻柔"),
    ("standard", "标准"),
    ("strong", "较强"),
    ("manual", "手动"),
)
CROSSFEED_PRESET_LABELS = dict(CROSSFEED_PRESETS)
CROSSFEED_PRESET_VALUES = {
    "light": (-18.0, 0.25, 5000.0),
    "standard": (-12.0, 0.40, 3200.0),
    "strong": (-7.0, 0.60, 2200.0),
}
DEFAULT_CROSSFEED_LEVEL_DB = -12.0
DEFAULT_CROSSFEED_DELAY_MS = 0.4
DEFAULT_CROSSFEED_CUTOFF_HZ = 3200.0


@dataclass(frozen=True)
class AudioFxSettings:
    crossfeed_preset: str = "off"
    crossfeed_level_db: float = DEFAULT_CROSSFEED_LEVEL_DB
    crossfeed_delay_ms: float = DEFAULT_CROSSFEED_DELAY_MS
    crossfeed_cutoff_hz: float = DEFAULT_CROSSFEED_CUTOFF_HZ
    balance: float = 0.0
    left_trim_db: float = 0.0
    right_trim_db: float = 0.0

    @property
    def crossfeed_enabled(self) -> bool:
        return self.crossfeed_preset != "off"

    @property
    def crossfeed_params(self) -> tuple[float, float, float]:
        if self.crossfeed_preset in CROSSFEED_PRESET_VALUES:
            return CROSSFEED_PRESET_VALUES[self.crossfeed_preset]
        return (
            self.crossfeed_level_db,
            self.crossfeed_delay_ms,
            self.crossfeed_cutoff_hz,
        )

    @property
    def active(self) -> bool:
        return (
            self.crossfeed_enabled
            or abs(self.balance) > 1e-6
            or abs(self.left_trim_db) > 1e-6
            or abs(self.right_trim_db) > 1e-6
        )

    def cache_key(self) -> tuple:
        return (
            self.crossfeed_preset if self.crossfeed_enabled else "off",
            round(self.crossfeed_level_db, 3) if self.crossfeed_preset == "manual" else None,
            round(self.crossfeed_delay_ms, 3) if self.crossfeed_preset == "manual" else None,
            round(self.crossfeed_cutoff_hz, 1) if self.crossfeed_preset == "manual" else None,
            round(self.balance, 4),
            round(self.left_trim_db, 3),
            round(self.right_trim_db, 3),
        )


def _clamp(value, low, high, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not np.isfinite(number):
        return default
    return max(low, min(high, number))


def load_audio_fx(settings_path: Path | str) -> AudioFxSettings:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    raw = settings.value("audio/fx", "")
    data = {}
    if raw:
        try:
            parsed = json.loads(str(raw))
            if isinstance(parsed, dict):
                data = parsed
        except (TypeError, ValueError, json.JSONDecodeError):
            data = {}
    preset = str(data.get("crossfeed_preset", "off") or "off")
    if preset not in CROSSFEED_PRESET_LABELS:
        preset = "off"
    return AudioFxSettings(
        crossfeed_preset=preset,
        crossfeed_level_db=_clamp(
            data.get("crossfeed_level_db", DEFAULT_CROSSFEED_LEVEL_DB),
            -30.0,
            0.0,
            DEFAULT_CROSSFEED_LEVEL_DB,
        ),
        crossfeed_delay_ms=_clamp(
            data.get("crossfeed_delay_ms", DEFAULT_CROSSFEED_DELAY_MS),
            0.0,
            2.0,
            DEFAULT_CROSSFEED_DELAY_MS,
        ),
        crossfeed_cutoff_hz=_clamp(
            data.get("crossfeed_cutoff_hz", DEFAULT_CROSSFEED_CUTOFF_HZ),
            500.0,
            20000.0,
            DEFAULT_CROSSFEED_CUTOFF_HZ,
        ),
        balance=_clamp(data.get("balance", 0.0), -1.0, 1.0, 0.0),
        left_trim_db=_clamp(data.get("left_trim_db", 0.0), -12.0, 12.0, 0.0),
        right_trim_db=_clamp(data.get("right_trim_db", 0.0), -12.0, 12.0, 0.0),
    )


def save_audio_fx(settings_path: Path | str, fx: AudioFxSettings) -> None:
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    settings.setValue(
        "audio/fx",
        json.dumps(
            {
                "crossfeed_preset": fx.crossfeed_preset,
                "crossfeed_level_db": float(fx.crossfeed_level_db),
                "crossfeed_delay_ms": float(fx.crossfeed_delay_ms),
                "crossfeed_cutoff_hz": float(fx.crossfeed_cutoff_hz),
                "balance": float(fx.balance),
                "left_trim_db": float(fx.left_trim_db),
                "right_trim_db": float(fx.right_trim_db),
            }
        ),
    )
    settings.sync()


def with_preset(fx: AudioFxSettings, preset: str) -> AudioFxSettings:
    if preset not in CROSSFEED_PRESET_LABELS:
        preset = "off"
    if preset in CROSSFEED_PRESET_VALUES:
        level, delay, cutoff = CROSSFEED_PRESET_VALUES[preset]
        return replace(
            fx,
            crossfeed_preset=preset,
            crossfeed_level_db=level,
            crossfeed_delay_ms=delay,
            crossfeed_cutoff_hz=cutoff,
        )
    return replace(fx, crossfeed_preset=preset)


def apply_audio_fx(
    audio: np.ndarray, sample_rate: int, fx: AudioFxSettings | None
) -> np.ndarray:
    """Apply crossfeed, then balance and per-ear trim. Works on stereo buffers."""
    if fx is None or not fx.active or audio.size == 0:
        return audio
    result = np.array(audio, dtype=np.float64, copy=True)
    if fx.crossfeed_enabled and result.ndim == 2 and result.shape[1] >= 2:
        from scipy.signal import butter, sosfilt

        level, delay_ms, cutoff_hz = fx.crossfeed_params
        gain = 10.0 ** (level / 20.0)
        sos = butter(2, cutoff_hz, "lowpass", fs=sample_rate, output="sos")
        delayed = int(round(delay_ms / 1000.0 * sample_rate))
        left = result[:, 0].copy()
        right = result[:, 1].copy()
        filtered_left = sosfilt(sos, left)
        filtered_right = sosfilt(sos, right)
        cross_to_left = np.zeros_like(right)
        cross_to_right = np.zeros_like(left)
        if delayed <= 0:
            cross_to_left[:] = filtered_right
            cross_to_right[:] = filtered_left
        elif delayed < len(left):
            cross_to_left[delayed:] = filtered_right[:-delayed]
            cross_to_right[delayed:] = filtered_left[:-delayed]
        result[:, 0] = left + gain * cross_to_left
        result[:, 1] = right + gain * cross_to_right
    if result.ndim == 2 and result.shape[1] >= 2:
        left_gain = 10.0 ** (fx.left_trim_db / 20.0)
        right_gain = 10.0 ** (fx.right_trim_db / 20.0)
        if fx.balance > 0:
            left_gain *= max(0.0, 1.0 - fx.balance)
        elif fx.balance < 0:
            right_gain *= max(0.0, 1.0 + fx.balance)
        if left_gain != 1.0:
            result[:, 0] *= left_gain
        if right_gain != 1.0:
            result[:, 1] *= right_gain
    else:
        gain = 10.0 ** ((fx.left_trim_db + fx.right_trim_db) / 40.0)
        if gain != 1.0:
            result *= gain
    return result.astype(np.float32, copy=False)
