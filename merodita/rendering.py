"""曲目预处理、分段渲染与缓存。"""

from __future__ import annotations

import dataclasses
import math
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from .audio_fx import AudioFxSettings, apply_audio_fx
from .audio_io import (
    AudioDecodeError,
    DecodedAudio,
    WaveformData,
    compute_waveform,
    decode_audio,
)
from .curves import CurveError, correction_curve, load_curve_file
from .device_chain import DeviceChainSettings
from .device_dsp import apply_device_chain, device_chain_has_effect
from .dsp import apply_fir, design_minimum_phase_fir
from .loudness import integrated_loudness, loudness_match_gain
from .manual_eq import ManualEq, apply_manual_eq, default_manual_eq, manual_eq_active
from .models import SegmentDraft
from .timeline import canonical_segments

PEAK_CEILING = 0.98
STEM_CACHE_LIMIT = 8


class RenderCancelled(RuntimeError):
    pass


@dataclass(frozen=True)
class CurveRef:
    id: int
    name: str
    path: str


@dataclass
class RenderRequest:
    job_id: int
    track_id: int
    track_path: str
    duration_ms: int
    sample_rate: int
    source: CurveRef | None
    targets: dict[int, CurveRef]
    segments: list[SegmentDraft]
    crossfade_ms: int
    manual_eq: ManualEq = field(default_factory=default_manual_eq)
    audio_fx: AudioFxSettings | None = None
    device_chain: DeviceChainSettings | None = None
    progress: Callable[[str], None] | None = field(default=None, repr=False, compare=False)
    should_cancel: Callable[[], bool] | None = field(default=None, repr=False, compare=False)


@dataclass
class RenderResult:
    job_id: int
    track_id: int
    sample_rate: int
    processed: np.ndarray
    dry: np.ndarray
    waveform: WaveformData
    warnings: list[str]
    safety_gain_db: float
    bypass_all: bool = False
    loudness_gain_db: float = 0.0
    reference_lufs: float | None = None
    normalized_lufs: float | None = None
    loudness_matched: bool = False
    manual_loudness_applied: bool = False
    device_applied: bool = False
    processed_changed: bool = False

    @property
    def frames(self) -> int:
        return int(self.dry.shape[0])

    @property
    def duration_ms(self) -> int:
        return int(round(self.frames / self.sample_rate * 1000.0))


def _render_signature(
    request: RenderRequest,
    segments: list[SegmentDraft],
    duration_ms: int,
) -> tuple:
    stamp = _file_stamp(Path(request.track_path))
    targets = tuple(sorted((target_id, ref.id) for target_id, ref in request.targets.items()))
    return (
        request.track_id,
        request.track_path,
        stamp,
        duration_ms,
        request.sample_rate,
        request.source.id if request.source else None,
        targets,
        tuple(
            (
                segment.start_ms,
                segment.end_ms,
                segment.target_id,
                round(float(segment.manual_gain_db), 4),
            )
            for segment in segments
        ),
        int(request.crossfade_ms),
        request.manual_eq.cache_key(),
        request.audio_fx.cache_key() if request.audio_fx is not None else None,
        request.device_chain.cache_key() if request.device_chain is not None else None,
    )


def render_request_key(request: RenderRequest) -> tuple:
    """Public cache key used by the UI prefetcher; no audio needs to be decoded."""
    duration_ms = max(1, int(request.duration_ms))
    segments = canonical_segments(request.segments, duration_ms)
    return _render_signature(request, segments, duration_ms)


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return int(stat.st_mtime_ns), int(stat.st_size)


def _smoothstep(values: np.ndarray) -> np.ndarray:
    clipped = np.clip(values, 0.0, 1.0)
    return clipped * clipped * (3.0 - 2.0 * clipped)


def _apply_interval_loudness(
    processed: np.ndarray,
    segment_frames: list[tuple[int, int, int | None]],
    gains_db: list[float],
    crossfade_frames: int,
) -> np.ndarray:
    """在自动等响度匹配后叠加各区间的手动响度增益。

    增益边界沿用段落淡化长度做平滑过渡，避免硬切换造成咔哒声。
    """
    if not any(abs(float(gain)) > 1e-9 for gain in gains_db):
        return processed
    frames = processed.shape[0]
    envelope = np.ones(frames, dtype=np.float64)
    for (start, end, _target), gain in zip(segment_frames, gains_db):
        if end > start:
            envelope[start:end] = 10.0 ** (float(gain) / 20.0)
    if len(segment_frames) > 1 and crossfade_frames > 1:
        half = crossfade_frames // 2
        if half > 0:
            window = _smoothstep(
                np.linspace(0.0, 1.0, crossfade_frames, dtype=np.float64)
            )
            for index in range(len(segment_frames) - 1):
                left_start, left_end, _left_target = segment_frames[index]
                right_start, right_end, _right_target = segment_frames[index + 1]
                left_gain = float(gains_db[index])
                right_gain = float(gains_db[index + 1])
                if abs(left_gain - right_gain) < 1e-9:
                    continue
                if left_end <= left_start or right_end <= right_start:
                    continue
                start = left_end - half
                end = start + crossfade_frames
                if start < 0 or end > frames:
                    continue
                left_amplitude = 10.0 ** (left_gain / 20.0)
                right_amplitude = 10.0 ** (right_gain / 20.0)
                envelope[start:end] = (
                    left_amplitude * (1.0 - window) + right_amplitude * window
                )
    if processed.ndim == 2:
        return (processed * envelope[:, None]).astype(np.float32, copy=False)
    return (processed * envelope).astype(np.float32, copy=False)


class RenderEngine:
    """由一个后台线程串行调用，内部缓存最后使用的曲目、干声和滤波结果。"""

    def __init__(self) -> None:
        self._track_key: tuple | None = None
        self._decoded: DecodedAudio | None = None
        self._waveform: WaveformData | None = None
        self._source_id: int | None = None
        self._stem_cache: OrderedDict[tuple, np.ndarray] = OrderedDict()
        self._filter_cache: dict[tuple, np.ndarray] = {}
        self._correction_cache: dict[tuple, tuple[np.ndarray, list[str]]] = {}
        self._last_signature: tuple | None = None
        self._last_result: RenderResult | None = None
        # The mastered dry signal and its measured loudness depend only on the
        # decoded track and the master effects, not on target/EQ selection.
        self._dry_master_key: tuple | None = None
        self._dry_master: np.ndarray | None = None
        self._dry_master_lufs: float | None = None

    def _clear_track(self) -> None:
        self._track_key = None
        self._decoded = None
        self._waveform = None
        self._stem_cache.clear()
        self._last_signature = None
        self._last_result = None
        self._dry_master_key = None
        self._dry_master = None
        self._dry_master_lufs = None

    def _clear_source(self) -> None:
        self._source_id = None
        self._stem_cache.clear()
        self._last_signature = None
        self._last_result = None

    def _get_correction(self, source: CurveRef, target: CurveRef) -> tuple[np.ndarray, list[str]]:
        key = (source.id, target.id)
        if key in self._correction_cache:
            correction, warnings = self._correction_cache[key]
            return correction, list(warnings)
        source_curve = load_curve_file(source.path)
        target_curve = load_curve_file(target.path)
        calculated = correction_curve(source_curve, target_curve)
        warnings = list(calculated.warnings)
        self._correction_cache[key] = (calculated.gain_db.copy(), warnings)
        return calculated.gain_db, warnings

    def _get_filter(self, request: RenderRequest, target: CurveRef) -> np.ndarray:
        assert request.source is not None
        key = (request.source.id, target.id, request.sample_rate)
        fir = self._filter_cache.get(key)
        if fir is not None:
            return fir
        source_curve = load_curve_file(request.source.path)
        target_curve = load_curve_file(target.path)
        calculated = correction_curve(source_curve, target_curve)
        fir = design_minimum_phase_fir(calculated, request.sample_rate).astype(np.float32)
        self._filter_cache[key] = fir
        return fir

    def _ensure_track(self, request: RenderRequest) -> DecodedAudio:
        path = Path(request.track_path)
        stamp = _file_stamp(path)
        track_key = (request.track_id, str(path), stamp, request.sample_rate)
        if self._track_key == track_key and self._decoded is not None:
            return self._decoded
        if request.progress:
            request.progress("正在读取音频")
        decoded = decode_audio(path, request.sample_rate)
        self._track_key = track_key
        self._decoded = decoded
        self._waveform = compute_waveform(decoded.dry)
        self._stem_cache.clear()
        self._last_signature = None
        self._last_result = None
        self._dry_master_key = None
        self._dry_master = None
        self._dry_master_lufs = None
        return decoded

    def render(self, request: RenderRequest) -> RenderResult:
        if request.should_cancel and request.should_cancel():
            raise RenderCancelled()
        decoded = self._ensure_track(request)
        if request.should_cancel and request.should_cancel():
            raise RenderCancelled()
        duration_ms = decoded.duration_ms
        segments = canonical_segments(request.segments, duration_ms)
        signature = self._signature(request, segments, duration_ms)
        if self._last_signature == signature and self._last_result is not None:
            return dataclasses.replace(self._last_result, job_id=request.job_id)

        source_changed = request.source.id if request.source else None
        if source_changed != self._source_id:
            self._source_id = source_changed
            self._stem_cache.clear()

        warnings: list[str] = []
        warning_seen: set[str] = set()

        def add_warning(message: str) -> None:
            if message and message not in warning_seen:
                warning_seen.add(message)
                warnings.append(message)

        if request.source is None:
            add_warning("尚未选择源耳机，当前播放原声")
        if any(seg.target_id is not None for seg in segments) and request.source is None:
            add_warning("时间轴里设置了目标耳机，但缺少源耳机，暂时无法进行补偿")

        frames = decoded.frames
        sample_rate = decoded.sample_rate
        bypass_all = request.source is None or all(seg.target_id is None for seg in segments)

        # 将时间轴换算为采样帧，同时保证首尾完整覆盖。
        segment_frames: list[tuple[int, int, int | None]] = []
        for index, segment in enumerate(segments):
            start_frame = 0 if index == 0 else int(round(segment.start_ms / 1000.0 * sample_rate))
            end_frame = (
                frames
                if index == len(segments) - 1
                else int(round(segment.end_ms / 1000.0 * sample_rate))
            )
            start_frame = max(0, min(frames, start_frame))
            end_frame = max(0, min(frames, end_frame))
            segment_frames.append((start_frame, end_frame, segment.target_id))

        crossfade_frames = int(round(request.crossfade_ms / 1000.0 * sample_rate))
        valid_lengths = [end - start for start, end, _ in segment_frames if end > start]
        if crossfade_frames > 0 and len(segment_frames) > 1 and valid_lengths:
            crossfade_frames = min(crossfade_frames, min(valid_lengths))
        else:
            crossfade_frames = 0

        dry = decoded.dry
        if bypass_all:
            processed = dry.copy()
        else:
            current_stems: dict[int, np.ndarray | None] = {}

            def stem_for(target_id: int | None) -> np.ndarray:
                if target_id is None:
                    return dry
                if request.source is not None and target_id == request.source.id:
                    return dry
                if target_id in current_stems:
                    cached = current_stems[target_id]
                    return dry if cached is None else cached
                target = request.targets.get(target_id)
                if target is None:
                    add_warning("时间轴引用的目标耳机不存在，该段已按原声处理")
                    current_stems[target_id] = None
                    return dry
                key = (request.source.id, target.id, request.sample_rate)  # type: ignore[union-attr]
                cached_stem = self._stem_cache.get(key)
                if cached_stem is None:
                    if request.should_cancel and request.should_cancel():
                        raise RenderCancelled()
                    if request.progress:
                        request.progress(f"正在处理目标耳机：{target.name}")
                    correction, correction_warnings = self._get_correction(request.source, target)  # type: ignore[arg-type]
                    for warning in correction_warnings:
                        add_warning(warning)
                    fir = self._get_filter(request, target)
                    cached_stem = apply_fir(dry, fir)
                    if request.should_cancel and request.should_cancel():
                        raise RenderCancelled()
                    self._stem_cache[key] = cached_stem
                    self._stem_cache.move_to_end(key)
                else:
                    self._stem_cache.move_to_end(key)
                current_stems[target_id] = cached_stem
                return cached_stem

            processed = np.zeros_like(dry)
            for index, (start_frame, end_frame, target_id) in enumerate(segment_frames):
                if end_frame <= start_frame:
                    continue
                stem = stem_for(target_id)
                processed[start_frame:end_frame] = stem[start_frame:end_frame]

            if crossfade_frames > 0:
                half = crossfade_frames // 2
                window = np.linspace(0.0, 1.0, crossfade_frames, dtype=np.float32)
                weight = _smoothstep(window)
                inverse = 1.0 - weight
                for index in range(len(segment_frames) - 1):
                    left_start, left_end, left_target = segment_frames[index]
                    right_start, right_end, right_target = segment_frames[index + 1]
                    if left_target == right_target:
                        continue
                    left_stem = stem_for(left_target)
                    right_stem = stem_for(right_target)
                    if left_stem is right_stem:
                        continue
                    boundary = left_end
                    start = boundary - half
                    end = start + crossfade_frames
                    if start < 0 or end > frames:
                        continue
                    processed[start:end] = (
                        left_stem[start:end] * inverse[:, None] + right_stem[start:end] * weight[:, None]
                    )

            # 只保留当前轨道最近的若干目标滤波器结果。
            while len(self._stem_cache) > STEM_CACHE_LIMIT:
                self._stem_cache.popitem(last=False)

        manual_changed = manual_eq_active(request.manual_eq)
        if manual_changed:
            if request.progress:
                request.progress("正在应用手动均衡器")
            processed = apply_manual_eq(processed, request.manual_eq, sample_rate)
            if request.should_cancel and request.should_cancel():
                raise RenderCancelled()

        device_applied = bool(
            request.device_chain is not None
            and device_chain_has_effect(request.device_chain)
        )
        if device_applied:
            # Deliberate decision: the device flavour is part of the processed
            # branch only. The dry reference is the same unflavoured input used
            # for the original A/B path and for loudness matching. Putting this
            # after manual EQ keeps the existing headphone compensation intact;
            # putting it before audio_fx keeps crossfeed/reverb as master FX
            # shared by both branches.
            if request.progress:
                request.progress("正在应用器材模拟")
            processed = apply_device_chain(
                processed,
                sample_rate,
                request.device_chain,
                should_cancel=request.should_cancel,
            )
            if request.should_cancel and request.should_cancel():
                raise RenderCancelled()

        fx_changed = request.audio_fx is not None and request.audio_fx.active
        fx_key = request.audio_fx.cache_key() if request.audio_fx is not None else None
        dry_key = (self._track_key, fx_key)
        cached_dry_lufs = self._dry_master_lufs if self._dry_master_key == dry_key else None
        if fx_changed:
            if request.progress:
                request.progress("正在应用 Crossfeed 与声道设置")
            processed = apply_audio_fx(processed, sample_rate, request.audio_fx)
            if self._dry_master_key == dry_key and self._dry_master is not None:
                dry = self._dry_master
            else:
                dry = apply_audio_fx(dry, sample_rate, request.audio_fx)
                self._dry_master_key = dry_key
                self._dry_master = dry
                self._dry_master_lufs = None
                cached_dry_lufs = None
            if request.should_cancel and request.should_cancel():
                raise RenderCancelled()
        else:
            self._dry_master_key = dry_key
            self._dry_master = dry

        loudness_gain_db = 0.0
        reference_lufs: float | None = None
        normalized_lufs: float | None = None
        loudness_matched = False
        processed_changed = not bypass_all or manual_changed or device_applied or fx_changed
        if processed_changed:
            if request.progress:
                request.progress("正在匹配原声响度")
            loudness_gain_db, reference_lufs, normalized_lufs = loudness_match_gain(
                dry, processed, sample_rate, reference_lufs=cached_dry_lufs
            )
            if reference_lufs is not None and normalized_lufs is not None:
                loudness_matched = True
                if abs(loudness_gain_db) > 1e-6:
                    processed = (
                        processed * (10.0 ** (loudness_gain_db / 20.0))
                    ).astype(np.float32, copy=False)
                normalized_lufs += loudness_gain_db
            if request.should_cancel and request.should_cancel():
                raise RenderCancelled()
        else:
            reference_lufs = cached_dry_lufs
            if reference_lufs is None:
                reference_lufs = integrated_loudness(dry, sample_rate)
            normalized_lufs = reference_lufs
            loudness_matched = reference_lufs is not None
        if self._dry_master_key == dry_key and reference_lufs is not None:
            self._dry_master_lufs = reference_lufs

        manual_loudness_applied = any(
            abs(float(segment.manual_gain_db)) > 1e-9 for segment in segments
        )
        if manual_loudness_applied:
            if request.progress:
                request.progress("正在应用区间手动响度")
            processed = _apply_interval_loudness(
                processed,
                segment_frames,
                [float(segment.manual_gain_db) for segment in segments],
                crossfade_frames,
            )
            if request.should_cancel and request.should_cancel():
                raise RenderCancelled()

        dry_peak = float(np.max(np.abs(dry))) if dry.size else 0.0
        processed_peak = float(np.max(np.abs(processed))) if processed.size else 0.0
        peak = max(dry_peak, processed_peak)
        gain = 1.0
        if peak > PEAK_CEILING and peak > 0.0:
            gain = PEAK_CEILING / peak
        if gain != 1.0:
            processed = (processed * gain).astype(np.float32, copy=False)
            dry_out = (dry * gain).astype(np.float32, copy=False)
        else:
            dry_out = dry
        safety_gain_db = 20.0 * math.log10(gain) if gain > 0 else -math.inf

        waveform = self._waveform if gain == 1.0 else compute_waveform(dry_out)
        if waveform is None:
            waveform = compute_waveform(dry_out)
        result = RenderResult(
            job_id=request.job_id,
            track_id=request.track_id,
            sample_rate=sample_rate,
            processed=processed,
            dry=dry_out,
            waveform=waveform,
            warnings=warnings,
            safety_gain_db=safety_gain_db,
            bypass_all=bypass_all,
            loudness_gain_db=loudness_gain_db,
            reference_lufs=reference_lufs,
            normalized_lufs=normalized_lufs,
            loudness_matched=loudness_matched,
            manual_loudness_applied=manual_loudness_applied,
            device_applied=device_applied,
            processed_changed=processed_changed,
        )
        self._last_signature = signature
        self._last_result = result
        return result

    def _signature(
        self,
        request: RenderRequest,
        segments: list[SegmentDraft],
        duration_ms: int,
    ) -> tuple:
        return _render_signature(request, segments, duration_ms)

    @staticmethod
    def warm_up_dependencies() -> None:
        """Import the slow DSP stacks off the UI thread."""
        try:
            import scipy.fft  # noqa: F401
            import scipy.signal  # noqa: F401
            import scipy.ndimage  # noqa: F401
        except Exception:
            pass
