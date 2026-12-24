"""最小相位 FIR 设计与卷积。"""

from __future__ import annotations

import math

import numpy as np

from .curves import CorrectionCurve

TAPER_OCTAVES = 1.0 / 6.0
MIN_TAPS = 8192
TARGET_FILTER_SECONDS = 0.5


def _smoothstep(value: np.ndarray) -> np.ndarray:
    value = np.clip(value, 0.0, 1.0)
    return value * value * (3.0 - 2.0 * value)


def filter_tap_count(sample_rate: int) -> int:
    desired = max(MIN_TAPS, int(sample_rate * TARGET_FILTER_SECONDS))
    return int(1 << math.ceil(math.log2(desired)))


def _tapered_gain(correction: CorrectionCurve, frequencies: np.ndarray) -> np.ndarray:
    low = correction.low_hz
    high = correction.high_hz
    gain = np.zeros_like(frequencies, dtype=np.float64)
    mask = (frequencies >= low) & (frequencies <= high)
    if not np.any(mask):
        return gain

    band = frequencies[mask]
    values = correction.evaluate(band)
    taper = TAPER_OCTAVES
    low_full = min(low * (2.0**taper), high)
    high_full = max(high / (2.0**taper), low)

    weight = np.ones_like(band)
    if low_full > low:
        low_mask = band < low_full
        progress = (np.log(band[low_mask]) - math.log(low)) / (math.log(low_full) - math.log(low))
        weight[low_mask] = _smoothstep(progress)
    if high_full < high:
        high_mask = band > high_full
        progress = (math.log(high) - np.log(band[high_mask])) / (
            math.log(high) - math.log(high_full)
        )
        weight[high_mask] = _smoothstep(progress)

    gain[mask] = values * weight
    return gain


def design_minimum_phase_fir(
    correction: CorrectionCurve,
    sample_rate: int,
    *,
    taps: int | None = None,
    fft_size: int | None = None,
) -> np.ndarray:
    """根据补偿曲线生成最小相位 FIR。FIR 不包含自动预增益。"""
    if sample_rate <= 0:
        raise ValueError("sample_rate 必须大于 0")
    taps = int(taps) if taps is not None else filter_tap_count(sample_rate)
    if taps < 64:
        raise ValueError("FIR 长度太短")
    if fft_size is None:
        fft_size = int(1 << math.ceil(math.log2(max(taps * 2, 65536))))

    frequencies = np.fft.rfftfreq(fft_size, d=1.0 / sample_rate)
    gain_db = _tapered_gain(correction, frequencies)

    # 由幅度谱求实倒谱，再构造因果复倒谱，得到最小相位系统。
    log_magnitude = gain_db * (math.log(10.0) / 20.0)
    cepstrum = np.fft.irfft(log_magnitude, n=fft_size)
    causal_cepstrum = np.zeros(fft_size, dtype=np.float64)
    causal_cepstrum[0] = cepstrum[0]
    half = fft_size // 2
    causal_cepstrum[1:half] = 2.0 * cepstrum[1:half]
    causal_cepstrum[half] = cepstrum[half]
    log_spectrum = np.fft.fft(causal_cepstrum)
    impulse = np.fft.ifft(np.exp(log_spectrum)).real

    fir = impulse[:taps].copy()
    # 截断处做很短的衰减，避免尾部截断产生高频毛刺。
    fade_length = min(256, taps // 8)
    if fade_length > 1:
        fade = np.linspace(1.0, 0.0, fade_length)
        fade = fade * fade * (3.0 - 2.0 * fade)
        fir[-fade_length:] *= fade

    if not np.all(np.isfinite(fir)):
        raise ValueError("滤波器生成失败，结果包含无效数值")
    return fir


def fir_response_db(fir: np.ndarray, sample_rate: int, frequencies: np.ndarray) -> np.ndarray:
    frequencies = np.asarray(frequencies, dtype=np.float64)
    size = int(1 << math.ceil(math.log2(max(len(fir) * 4, 65536))))
    response = np.fft.rfft(fir, n=size)
    response_frequencies = np.fft.rfftfreq(size, d=1.0 / sample_rate)
    magnitude = np.abs(response)
    magnitude = np.maximum(magnitude, 1e-12)
    db = 20.0 * np.log10(magnitude)
    return np.interp(frequencies, response_frequencies, db)


def apply_fir(audio: np.ndarray, fir: np.ndarray, *, fast: bool = True) -> np.ndarray:
    from scipy.signal import fftconvolve, oaconvolve

    if audio.ndim == 1:
        channels = [audio]
    else:
        channels = [audio[:, index] for index in range(audio.shape[1])]
    processed = []
    for channel in channels:
        if fast and len(channel) > len(fir) * 4:
            filtered = oaconvolve(channel, fir, mode="full")
        else:
            filtered = fftconvolve(channel, fir, mode="full")
        processed.append(filtered[: len(channel)].astype(np.float32, copy=False))
    if audio.ndim == 1:
        return processed[0]
    return np.stack(processed, axis=1)
