"""播放链路末端的交叉馈送、声道平衡与左右耳微调。"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import lru_cache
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
REVERB_PRESETS = (
    ("off", "无"),
    ("classroom", "教室"),
    ("bathroom", "浴室"),
    ("large_flat", "大平层"),
    ("minimal_living", "极简客厅"),
    ("cave", "山洞"),
    ("church", "教堂"),
    ("rooftop", "天台"),
    ("studio", "录音室"),
    ("concert_hall", "音乐厅"),
    ("concert", "演唱会现场"),
    ("work_desk", "工作桌面"),
    ("small_bedroom", "小卧室"),
    ("tatami_room", "榻榻米和室"),
    ("late_night_study", "深夜书房"),
    ("car_cabin", "轿车驾驶座"),
    ("midnight_convenience_store", "凌晨便利店"),
    ("cafe", "咖啡馆"),
    ("old_library", "木质老图书馆"),
    ("underground_parking", "地下停车场"),
    ("european_stone_church", "欧洲老教堂石穹顶"),
    ("high_speed_rail_business", "高铁商务座"),
    ("old_stone_alley", "老城石板巷"),
    ("last_metro_station", "末班地铁站"),
    ("airport_terminal", "机场航站楼大厅"),
    ("early_morning_park", "清晨公园"),
    ("seaside_seawall", "海边防波堤"),
    ("open_air_festival", "露天音乐节后排草坪"),
)
REVERB_PRESET_LABELS = dict(REVERB_PRESETS)
# (RT60 seconds, pre-delay ms, damping cutoff Hz)
REVERB_PRESET_VALUES = {
    "classroom": (0.55, 8.0, 5000.0),
    "bathroom": (0.90, 4.0, 6500.0),
    "large_flat": (0.80, 18.0, 4500.0),
    "minimal_living": (0.50, 12.0, 4200.0),
    "cave": (2.60, 35.0, 2400.0),
    "church": (3.20, 30.0, 3000.0),
    "rooftop": (0.30, 5.0, 7500.0),
    "studio": (0.22, 6.0, 5500.0),
    "concert_hall": (2.20, 28.0, 3500.0),
    "concert": (1.70, 24.0, 3800.0),
    # 17 scene presets. Values are chosen inside the listening table ranges.
    "work_desk": (0.25, 7.5, 6500.0),
    "small_bedroom": (0.42, 10.0, 3300.0),
    "tatami_room": (0.50, 12.5, 3800.0),
    "late_night_study": (0.55, 15.0, 3500.0),
    "car_cabin": (0.20, 3.5, 5000.0),
    "midnight_convenience_store": (0.60, 12.5, 7200.0),
    "cafe": (0.75, 18.5, 3400.0),
    "old_library": (1.10, 25.0, 4200.0),
    "underground_parking": (2.85, 32.5, 1900.0),
    "european_stone_church": (4.75, 52.5, 2800.0),
    "high_speed_rail_business": (0.325, 7.5, 3000.0),
    "old_stone_alley": (1.00, 23.0, 4600.0),
    "last_metro_station": (2.30, 32.5, 5800.0),
    "airport_terminal": (2.60, 40.0, 5000.0),
    "early_morning_park": (0.55, 28.0, 5500.0),
    "seaside_seawall": (0.65, 42.0, 3800.0),
    "open_air_festival": (1.05, 50.0, 3200.0),
}
# A short wet tail is not enough on its own for outdoors. These presets use
# a slightly longer pre-delay, gentle low-pass and a lower default wet level.
REVERB_RECOMMENDED_MIX = {
    "early_morning_park": 0.10,
    "seaside_seawall": 0.09,
    "open_air_festival": 0.12,
}
# (low-cut Hz, early-reflection scale); only special cases are listed.
REVERB_PRESET_TUNING = {
    "car_cabin": (55.0, 1.0),
    "underground_parking": (55.0, 1.0),
    "european_stone_church": (85.0, 1.0),
    "early_morning_park": (0.0, 0.40),
    "seaside_seawall": (0.0, 0.25),
    "open_air_festival": (0.0, 0.55),
}
DEFAULT_REVERB_PRESET = "classroom"
DEFAULT_REVERB_MIX = 0.18


@dataclass(frozen=True)
class AudioFxSettings:
    crossfeed_preset: str = "off"
    crossfeed_level_db: float = DEFAULT_CROSSFEED_LEVEL_DB
    crossfeed_delay_ms: float = DEFAULT_CROSSFEED_DELAY_MS
    crossfeed_cutoff_hz: float = DEFAULT_CROSSFEED_CUTOFF_HZ
    reverb_preset: str = DEFAULT_REVERB_PRESET
    reverb_mix: float = DEFAULT_REVERB_MIX
    balance: float = 0.0
    left_trim_db: float = 0.0
    right_trim_db: float = 0.0

    @property
    def crossfeed_enabled(self) -> bool:
        return self.crossfeed_preset != "off"

    @property
    def reverb_enabled(self) -> bool:
        return self.reverb_preset != "off" and self.reverb_mix > 1e-6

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
            or self.reverb_enabled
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
            self.reverb_preset,
            round(self.reverb_mix, 4),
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
        reverb_preset=(
            str(data.get("reverb_preset", DEFAULT_REVERB_PRESET))
            if str(data.get("reverb_preset", DEFAULT_REVERB_PRESET)) in REVERB_PRESET_LABELS
            else DEFAULT_REVERB_PRESET
        ),
        reverb_mix=_clamp(data.get("reverb_mix", DEFAULT_REVERB_MIX), 0.0, 1.0, DEFAULT_REVERB_MIX),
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
                "reverb_preset": fx.reverb_preset,
                "reverb_mix": float(fx.reverb_mix),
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


@lru_cache(maxsize=64)
def _room_impulse(sample_rate: int, preset: str, channel: int) -> np.ndarray:
    """Deterministic synthetic room impulse response used for space presets."""
    from scipy.signal import butter, sosfilt

    rt60, predelay_ms, damping_hz = REVERB_PRESET_VALUES[preset]
    rng = np.random.default_rng(20261224 + sum(ord(c) for c in preset) * 7 + channel * 97)
    frames = max(1, int(sample_rate * rt60))
    time = np.arange(frames, dtype=np.float64) / sample_rate
    noise = rng.standard_normal(frames)
    envelope = np.exp(-time * (6.9078 / max(0.05, rt60)))
    sos = butter(2, min(damping_hz, sample_rate * 0.45), "lowpass", fs=sample_rate, output="sos")
    impulse = sosfilt(sos, noise) * envelope
    low_cut_hz, early_scale = REVERB_PRESET_TUNING.get(preset, (0.0, 1.0))
    for delay_s, gain in ((0.011, 0.35), (0.023, 0.22), (0.037, 0.14), (0.053, 0.08)):
        index = int(delay_s * sample_rate)
        if index < frames:
            impulse[index] += gain * early_scale
    if low_cut_hz > 0.0:
        high_sos = butter(2, low_cut_hz, "highpass", fs=sample_rate, output="sos")
        impulse = sosfilt(high_sos, impulse)
    predelay = int(round(predelay_ms / 1000.0 * sample_rate))
    impulse = np.concatenate([np.zeros(predelay), impulse])
    energy = float(np.sqrt(np.sum(impulse * impulse)))
    return (impulse / energy if energy > 1e-12 else impulse).astype(np.float32)


def _apply_reverb(audio: np.ndarray, sample_rate: int, fx: AudioFxSettings) -> np.ndarray:
    from scipy.signal import fftconvolve

    if not fx.reverb_enabled or audio.ndim != 2 or audio.shape[1] < 2:
        return audio
    wet = np.zeros_like(audio, dtype=np.float64)
    for channel in range(2):
        impulse = _room_impulse(sample_rate, fx.reverb_preset, channel)
        wet[:, channel] = fftconvolve(audio[:, channel], impulse, mode="full")[: len(audio)]
    mix = max(0.0, min(1.0, float(fx.reverb_mix)))
    return ((1.0 - mix) * audio + mix * wet).astype(np.float32, copy=False)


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
    result = _apply_reverb(result.astype(np.float32, copy=False), sample_rate, fx)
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
