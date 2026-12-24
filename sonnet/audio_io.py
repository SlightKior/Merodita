"""音频解码、重采样和波形概览。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf


class AudioDecodeError(RuntimeError):
    pass


@dataclass
class DecodedAudio:
    dry: np.ndarray
    sample_rate: int
    source_sample_rate: int
    source_channels: int

    @property
    def frames(self) -> int:
        return int(self.dry.shape[0])

    @property
    def duration_ms(self) -> int:
        return int(round(self.frames / self.sample_rate * 1000.0))


@dataclass
class WaveformData:
    minimum: np.ndarray
    maximum: np.ndarray
    bins: int

    @property
    def duration_bins(self) -> int:
        return self.bins


def decode_audio(path: Path | str, sample_rate: int) -> DecodedAudio:
    path = Path(path)
    if not path.exists():
        raise AudioDecodeError(f"找不到音频文件：{path.name}")
    try:
        data, source_rate = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as exc:  # soundfile 对不同编码会抛不同类型的异常
        raise AudioDecodeError(f"读取音频失败：{path.name}") from exc
    if data.size == 0:
        raise AudioDecodeError(f"音频文件为空：{path.name}")
    if data.shape[1] > 2:
        raise AudioDecodeError("当前版本只支持单声道或双声道音频")
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] == 2:
        data = np.ascontiguousarray(data)
    else:
        raise AudioDecodeError("音频声道数无效")

    if not np.all(np.isfinite(data)):
        raise AudioDecodeError("音频中包含无效数值")

    source_channels = data.shape[1]
    if int(source_rate) != int(sample_rate):
        from scipy.signal import resample_poly

        divisor = math.gcd(int(source_rate), int(sample_rate))
        up = int(sample_rate) // divisor
        down = int(source_rate) // divisor
        data = resample_poly(data, up, down, axis=0).astype(np.float32, copy=False)
        data = np.ascontiguousarray(data)

    return DecodedAudio(
        dry=data.astype(np.float32, copy=False),
        sample_rate=int(sample_rate),
        source_sample_rate=int(source_rate),
        source_channels=source_channels,
    )


def compute_waveform(audio: np.ndarray, bins: int = 2400) -> WaveformData:
    if audio.ndim == 2:
        mono = np.mean(audio, axis=1)
    else:
        mono = audio
    if mono.size == 0:
        return WaveformData(np.zeros(1), np.zeros(1), 1)
    bins = max(1, min(int(bins), int(mono.size)))
    edges = np.linspace(0, mono.size, bins + 1, dtype=np.int64)
    starts = np.unique(edges[:-1])
    minima = np.minimum.reduceat(mono, starts).astype(np.float32)
    maxima = np.maximum.reduceat(mono, starts).astype(np.float32)
    return WaveformData(minima, maxima, int(starts.size))
