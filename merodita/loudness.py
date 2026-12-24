"""K 加权响度测量。按 ITU-R BS.1770 / EBU R128 的 400 ms 门控积分响度估算。"""

from __future__ import annotations

import math

import numpy as np


def _k_weighting_sections(sample_rate: int) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """返回 48 kHz 参考设计的 K 加权两级 biquad，按实际采样率重新计算。"""
    # ITU-R BS.1770-4 的 K 加权原型参数。
    shelf_fc = 1681.974450955533
    shelf_gain_db = 3.999843853973347
    shelf_q = 0.7071752369554196
    highpass_fc = 38.13547087602444
    highpass_q = 0.5003270373238773

    rate = float(sample_rate)
    k = math.tan(math.pi * shelf_fc / rate)
    vh = 10.0 ** (shelf_gain_db / 20.0)
    vb = vh**0.4996667741545416
    a0 = 1.0 + k / shelf_q + k * k
    shelf = (
        (vh + vb * k / shelf_q + k * k) / a0,
        2.0 * (k * k - vh) / a0,
        (vh - vb * k / shelf_q + k * k) / a0,
        2.0 * (k * k - 1.0) / a0,
        (1.0 - k / shelf_q + k * k) / a0,
    )

    k = math.tan(math.pi * highpass_fc / rate)
    a0 = 1.0 + k / highpass_q + k * k
    highpass = (
        1.0,
        -2.0,
        1.0,
        2.0 * (k * k - 1.0) / a0,
        (1.0 - k / highpass_q + k * k) / a0,
    )
    return shelf, highpass


def integrated_loudness(audio: np.ndarray, sample_rate: int) -> float | None:
    """返回响度（LUFS）。静音或无效输入返回 None。"""
    values = np.asarray(audio, dtype=np.float64)
    if values.size == 0 or sample_rate <= 0:
        return None
    if values.ndim == 1:
        values = values[:, None]
    if values.ndim != 2:
        return None
    if not np.isfinite(values).all():
        values = np.nan_to_num(values)
    try:
        from scipy.signal import lfilter
    except Exception:
        return None

    shelf, highpass = _k_weighting_sections(int(sample_rate))
    weighted = values
    for b0, b1, b2, a1, a2 in (shelf, highpass):
        weighted = lfilter((b0, b1, b2), (1.0, a1, a2), weighted, axis=0)
    if not np.any(weighted):
        return None

    block = max(1, int(round(0.4 * sample_rate)))
    hop = max(1, int(round(0.1 * sample_rate)))
    total = int(weighted.shape[0])
    if total < block:
        padded = np.zeros((block, weighted.shape[1]), dtype=np.float64)
        padded[:total] = weighted
        weighted = padded
        total = block

    squared = weighted * weighted
    cumulative = np.vstack(
        [np.zeros((1, squared.shape[1]), dtype=np.float64), np.cumsum(squared, axis=0)]
    )
    starts = np.arange(0, total - block + 1, hop, dtype=np.int64)
    if starts.size == 0:
        starts = np.array([0], dtype=np.int64)
    block_energies = (cumulative[starts + block] - cumulative[starts]) / block
    # 左右声道权重都是 1。当前应用只支持单声道或双声道。
    energy = np.sum(block_energies, axis=1)
    positive = energy > 0.0
    if not np.any(positive):
        return None
    absolute_gate = -70.0
    loudness = -0.691 + 10.0 * np.log10(energy[positive])
    absolute_mask = loudness > absolute_gate
    if not np.any(absolute_mask):
        return None
    gated_energy = energy[positive][absolute_mask]
    relative_gate = -0.691 + 10.0 * math.log10(float(np.mean(gated_energy))) - 10.0
    relative_mask = loudness[absolute_mask] > relative_gate
    if not np.any(relative_mask):
        return None
    final_energy = float(np.mean(gated_energy[relative_mask]))
    if not final_energy > 0.0:
        return None
    return -0.691 + 10.0 * math.log10(final_energy)


def loudness_match_gain(
    reference: np.ndarray,
    processed: np.ndarray,
    sample_rate: int,
    *,
    reference_lufs: float | None = None,
) -> tuple[float, float | None, float | None]:
    """返回把 processed 的积分响度对齐到 reference 的 dB 增益。

    可传入已经测得的原声响度，避免同一干声被反复分析；算法与数值完全一致。
    """
    if reference_lufs is None:
        reference_lufs = integrated_loudness(reference, sample_rate)
    processed_lufs = integrated_loudness(processed, sample_rate)
    if reference_lufs is None or processed_lufs is None:
        return 0.0, reference_lufs, processed_lufs
    gain = reference_lufs - processed_lufs
    # 极端 EQ 也不做无限放大的兜底；常规曲目一般只会在十几 dB 内调整。
    gain = max(-36.0, min(36.0, gain))
    return gain, reference_lufs, processed_lufs
