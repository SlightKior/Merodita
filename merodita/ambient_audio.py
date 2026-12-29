"""Pull-based environment-sound mixer for :class:`merodita.player.PlaybackEngine`.

Decoding, resampling and event scheduling happen on a worker thread.  The
PortAudio callback only reads already-prepared arrays (or advances three tiny
IIR filters for the procedural noises), applies smooth gains and adds the
ambient bus to the existing music buffer before its final volume and clip.
"""

from __future__ import annotations

import copy
import math
import queue
import threading
import time
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import lfilter, resample_poly

from .ambient import AmbientLayer, AmbientMix, AmbientStore

SMOOTH_TAU_S = 0.045
START_STOP_FADE_S = 0.230
SCENE_FADE_S = 0.800
PROCESS_NOISES = {"white", "pink", "brown"}
STREAM_AFTER_BYTES = 32 * 1024 * 1024
MAX_DECODE_CACHE_BYTES = 384 * 1024 * 1024
EVENT_SCHEDULE_STEPS = 256

# White unit variance, Paul Kellet pink filter, leaky brown integrator.
# Scales bring all three to roughly the same RMS as the calibrated recordings.
_PINK_B = (0.049922035, -0.095993537, 0.050612699, -0.004408786)
_PINK_A = (1.0, -2.494956002, 2.017265875, -0.522189400)
_BROWN_B = (1.0,)
_BROWN_A = (1.0, -0.995)
_NOISE_SCALE = {"white": 0.10, "pink": 1.153, "brown": 0.00981}


def ui_gain(value: float) -> float:
    """Perceptual slider mapping recommended by the Ambitus design."""

    return max(0.0, min(1.0, float(value) / 100.0)) ** 1.5


class _StreamingRecording:
    """Decode a rolling window off the callback thread for longer recordings."""

    def __init__(self, path: str, info, rate: int, *, loop: bool) -> None:
        self.path = path
        self.channels = info.channels
        self.source_frames = info.frames
        divisor = math.gcd(info.samplerate, rate)
        self.up = rate // divisor
        self.down = info.samplerate // divisor
        self.chunk = max(1, rate * 2 // self.up) * self.up
        total = (info.frames * self.up + self.down - 1) // self.down
        self.overlap = min(rate, total // 8) if loop else 0
        self.frames = total - self.overlap
        self.head = self._read(0, self.overlap) if self.overlap else None
        self.windows = {}
        self.requested = 0
        self.failed = False
        self.missed = False
        self.fill()

    def __len__(self) -> int:
        return self.frames

    def _read(self, start: int, end: int) -> np.ndarray:
        # Align the padded read to the rational resampling phase. The padding
        # covers scipy's default polyphase filter on either side of a block.
        padding = 12 * max(self.up, self.down)
        source_start = max(0, (start * self.down // self.up - padding) // self.down * self.down)
        source_end = min(self.source_frames, (end * self.down + self.up - 1) // self.up + padding)
        with sf.SoundFile(self.path) as stream:
            stream.seek(source_start)
            data = stream.read(source_end - source_start, dtype="float32", always_2d=self.channels == 2)
        if self.up != self.down:
            data = resample_poly(data, self.up, self.down, axis=0)
        offset = start - source_start // self.down * self.up
        result = data[offset:offset + end - start].copy()
        if len(result) != end - start or not np.isfinite(result).all():
            raise ValueError("ambient recording changed or is incomplete")
        return result

    def fill(self) -> None:
        current = self.requested // self.chunk
        last = (self.frames - 1) // self.chunk
        indexes = {0, *range(max(0, current - 1), min(last, current + 2) + 1)}
        if indexes == self.windows.keys():
            return
        windows = {}
        for index in sorted(indexes):
            if index in self.windows:
                windows[index] = self.windows[index]
                continue
            start = index * self.chunk
            end = min(self.frames, start + self.chunk)
            block = self._read(start + self.overlap, end + self.overlap)
            fade_start = max(start, self.frames - self.overlap)
            if fade_start < end and self.head is not None:
                fade_offset = fade_start - (self.frames - self.overlap)
                count = end - fade_start
                weights = (np.arange(fade_offset + 1, fade_offset + count + 1, dtype=np.float32)
                           / self.overlap)
                if self.channels == 2:
                    weights = weights[:, None]
                block[-count:] = block[-count:] * (1.0 - weights) + self.head[fade_offset:fade_offset + count] * weights
            windows[index] = block
        self.windows = windows

    def __getitem__(self, request: slice) -> np.ndarray:
        start, end = request.start, request.stop
        windows = self.windows
        index, offset = divmod(start, self.chunk)
        block = windows.get(index)
        if block is not None and end - start <= len(block) - offset:
            self.requested = end - 1
            return block[offset:offset + end - start]

        shape = (end - start, 2) if self.channels == 2 else (end - start,)
        output = np.zeros(shape, dtype=np.float32)
        position = start
        while position < end:
            index, offset = divmod(position, self.chunk)
            count = min(end - position, self.chunk - offset)
            block = windows.get(index)
            if block is None:
                self.missed = True
            else:
                output[position - start:position - start + count] = block[offset:offset + count]
            position += count
        self.requested = end - 1
        return output


@dataclass(frozen=True)
class VoiceSpec:
    uid: str
    source: str
    kind: str  # loop | random | noise
    rate: int
    paths: tuple[str, ...] = ()
    interval_min_s: float = 0.0
    interval_max_s: float = 0.0


@dataclass
class PreparedVoice:
    spec: VoiceSpec
    buffers: list[np.ndarray | _StreamingRecording] = field(default_factory=list)
    schedule: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class _VoiceState:
    spec: VoiceSpec
    buffers: list[np.ndarray | _StreamingRecording]
    schedule: list[tuple[int, int]]
    gain: float = 0.0
    pan: int = 0
    fade_in_pos: int = 0
    fade_in_total: int = 0
    retire_pos: int = -1
    retire_total: int = 0
    retire_start: float = 0.0
    loop_cursor: int = 0
    event_active: bool = False
    event_variant: int = 0
    event_pos: int = 0
    event_index: int = 0
    event_start_frame: int = 0
    next_event_frame: int = 0
    rng: np.random.Generator | None = None
    noise_zi: np.ndarray | None = None


class AmbientAudioEngine:
    """Owns the prepared ambient voices and mixes them on the audio callback."""

    def __init__(self, store: AmbientStore) -> None:
        self.store = store
        self._lock = threading.RLock()
        self._rate = 48000
        self._mix: AmbientMix | None = None
        self._follow = True
        self._suppressed = False
        self._timer_gain = 1.0
        self._requested_specs: tuple[VoiceSpec, ...] = ()
        self._requested_revision = 0
        self._ready_revision = 0
        self._installed_revision = -1
        self._ready_voices: dict[str, PreparedVoice] = {}
        self._ready_missing: set[str] = set()
        self._states: list[_VoiceState] = []
        self._gate = 0.0
        self._gate_curve = np.empty(2048, dtype=np.float32)
        self._gain_curve = np.empty(2048, dtype=np.float32)
        self._ramp_unit = np.empty(0, dtype=np.float32)
        self._work = np.empty((2048, 2), dtype=np.float32)
        self._frame_cursor = 0
        self._underrun_blocks = 0
        self._rendered_blocks = 0
        self._last_callback_seconds = 0.0
        self._queue: queue.Queue[Any] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._closed = False
        self._decode_cache: OrderedDict[tuple[str, int], np.ndarray] = OrderedDict()
        self._cache_bytes = 0

    # ----------------------------------------------------------- configuration
    @property
    def sample_rate(self) -> int:
        with self._lock:
            return self._rate

    @property
    def requesting(self) -> bool:
        with self._lock:
            return self._mix is not None

    def _spec_for_layer(self, layer: AmbientLayer, rate: int) -> VoiceSpec:
        source = self.store.sources.get(layer.source)
        if source is None:
            return VoiceSpec(layer.uid, layer.source, "missing", rate)
        if layer.source in PROCESS_NOISES or source.procedural:
            return VoiceSpec(layer.uid, layer.source, "noise", rate)
        random_mode = source.is_event or (not source.builtin and layer.mode == "random")
        if random_mode:
            paths = self.store.event_files(layer.source)
            low = layer.interval_min_s if layer.interval_min_s is not None else source.interval_min_s or 18.0
            high = layer.interval_max_s if layer.interval_max_s is not None else source.interval_max_s or max(low, 45.0)
            low = max(0.5, min(float(low), 3600.0))
            high = max(low, min(float(high), 3600.0))
            return VoiceSpec(layer.uid, layer.source, "random", rate, tuple(map(str, paths)), low, high)
        path = self.store.recording_file(layer.source)
        return VoiceSpec(layer.uid, layer.source, "loop", rate, (str(path),) if path is not None else ())

    def set_mix(self, mix: AmbientMix | None, *, rate: int, follow: bool = False) -> None:
        """Set the requested audible mix.

        ``mix=None`` fades the ambient bus out without disturbing the music
        path.  ``follow=True`` additionally gates output on music playback.
        """

        with self._lock:
            if self._closed:
                return
            rate = max(8000, min(192000, int(rate)))
            snapshot = mix.clone() if mix is not None else None
            specs = tuple(self._spec_for_layer(layer, rate) for layer in snapshot.layers) if snapshot else ()
            self._mix = snapshot
            self._follow = bool(follow)
            self._rate = rate
            if specs != self._requested_specs:
                self._requested_specs = specs
                self._requested_revision += 1
                self._ensure_worker()
                self._queue.put(
                    (self._requested_revision, rate, specs, self.store)
                )
            elif not specs:
                self._ready_voices = {}
                self._ready_missing = set()
                self._ready_revision = self._requested_revision

    def set_suppressed(self, suppressed: bool) -> None:
        with self._lock:
            self._suppressed = bool(suppressed)

    def set_timer_gain(self, value: float) -> None:
        """Runtime fade for the final ten seconds of a sleep timer (not persisted)."""

        with self._lock:
            self._timer_gain = max(0.0, min(1.0, float(value)))

    def set_rate(self, rate: int) -> None:
        """Notify the engine about a device-rate change while stopped."""

        with self._lock:
            self._rate = max(8000, min(192000, int(rate)))

    def refresh(self) -> None:
        """Re-enqueue the current structural request (for example after relinking)."""

        with self._lock:
            if self._closed or self._mix is None:
                return
            self._requested_specs = ()
            mix, rate, follow = self._mix, self._rate, self._follow
        self.set_mix(mix, rate=rate, follow=follow)

    # -------------------------------------------------------------- worker io
    def _ensure_worker(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop, name="merodita-ambient", daemon=True
        )
        self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            self._refill_streams()
            try:
                job = self._queue.get(timeout=0.025)
            except queue.Empty:
                continue
            if job is None:
                return
            revision, rate, specs, store = job
            # Coalesce bursts of preset/slider changes: only the newest request
            # is worth decoding.  The previous prepared buffers remain audible.
            while True:
                try:
                    newer = self._queue.get_nowait()
                except queue.Empty:
                    break
                if newer is None:
                    return
                revision, rate, specs, store = newer
            if revision < self._ready_revision:
                continue
            voices: dict[str, PreparedVoice] = {}
            missing: set[str] = set()
            try:
                cache: dict[tuple[str, bool], np.ndarray | _StreamingRecording] = {}
                for spec in specs:
                    with self._lock:
                        if self._closed:
                            return
                        if revision != self._requested_revision:
                            break
                    try:
                        if spec.kind == "noise":
                            voices[spec.uid] = PreparedVoice(spec)
                            continue
                        if not spec.paths:
                            missing.add(spec.source)
                            continue
                        buffers = []
                        loop = spec.kind == "loop" and spec.source not in self.store.builtin_sources
                        for path_text in spec.paths:
                            key = (path_text, loop)
                            if key not in cache:
                                cache[key] = self._prepare_recording(path_text, rate, loop=loop)
                            buffers.append(cache[key])
                        schedule: list[tuple[int, int]] = []
                        if spec.kind == "random":
                            schedule = self._make_schedule(spec, buffers)
                        voices[spec.uid] = PreparedVoice(spec, buffers, schedule)
                    except Exception:
                        # One damaged/missing layer must not silence the others.
                        missing.add(spec.source)
                with self._lock:
                    if not self._closed and revision == self._requested_revision:
                        self._ready_voices = voices
                        self._ready_missing = missing
                        self._ready_revision = revision
            except Exception:
                with self._lock:
                    if not self._closed and revision == self._requested_revision:
                        self._ready_voices = {}
                        self._ready_missing = {spec.source for spec in specs}
                        self._ready_revision = revision

    def _refill_streams(self) -> None:
        with self._lock:
            ready = tuple(self._ready_voices.values())
            states = tuple(self._states)
        for buffer in {buffer for voice in (*ready, *states) for buffer in voice.buffers
                       if isinstance(buffer, _StreamingRecording) and not buffer.failed}:
            try:
                buffer.fill()
            except (OSError, RuntimeError, ValueError):
                buffer.failed = True

    def _prepare_recording(self, path: str, rate: int, *, loop: bool):
        info = sf.info(path)
        if info.channels not in (1, 2) or info.frames <= 0 or not 8000 <= info.samplerate <= 192000:
            raise ValueError("unsupported ambient recording")
        decoded_bytes = info.frames * rate / info.samplerate * info.channels * 4
        if decoded_bytes > STREAM_AFTER_BYTES:
            return _StreamingRecording(path, info, rate, loop=loop)
        data = self._decode_cached(path, rate)
        if not loop:
            return data
        overlap = min(rate, len(data) // 8)
        if not overlap:
            return data
        result = data[overlap:].copy()
        weights = np.arange(1, overlap + 1, dtype=np.float32) / overlap
        if data.ndim == 2:
            weights = weights[:, None]
        result[-overlap:] = result[-overlap:] * (1.0 - weights) + data[:overlap] * weights
        return result

    def _decode_cached(self, path_text: str, rate: int) -> np.ndarray:
        key = (path_text, int(rate))
        cached = self._decode_cache.get(key)
        if cached is not None:
            self._decode_cache.move_to_end(key)
            return cached
        data, source_rate = sf.read(path_text, dtype="float32", always_2d=False)
        data = np.asarray(data, dtype=np.float32)
        if data.ndim > 2 or (data.ndim == 2 and data.shape[1] > 2):
            raise ValueError("ambient source has more than two channels")
        if data.ndim == 2 and data.shape[1] == 1:
            data = data[:, 0]
        if int(source_rate) != int(rate):
            divisor = math.gcd(int(source_rate), int(rate))
            data = resample_poly(data, int(rate) // divisor, int(source_rate) // divisor, axis=0)
            data = np.asarray(data, dtype=np.float32)
        data = np.ascontiguousarray(data, dtype=np.float32)
        # Never modify a cached recording when applying a fade for random mode.
        self._decode_cache[key] = data
        self._cache_bytes += int(data.nbytes)
        while self._cache_bytes > MAX_DECODE_CACHE_BYTES and len(self._decode_cache) > 1:
            _, old = self._decode_cache.popitem(last=False)
            self._cache_bytes -= int(old.nbytes)
        return data

    @staticmethod
    def _make_schedule(spec: VoiceSpec, buffers: list[np.ndarray | _StreamingRecording]) -> list[tuple[int, int]]:
        longest = max((len(buffer) / float(spec.rate) for buffer in buffers), default=0.0)
        low = max(spec.interval_min_s, longest + 0.35)
        high = max(spec.interval_max_s, low + 0.15)
        seed = zlib.crc32((spec.uid + ":" + spec.source).encode("utf-8")) & 0xFFFFFFFF
        rng = np.random.default_rng(seed)
        schedule: list[tuple[int, int]] = []
        # Start-to-start intervals leave clear gaps between events.  A schedule
        # this long covers many minutes for crackle, and hours for thunder.
        first = rng.uniform(low, high)
        schedule.append((max(1, int(round(first * spec.rate))), int(rng.integers(0, len(buffers)))))
        for _ in range(EVENT_SCHEDULE_STEPS - 1):
            interval = rng.uniform(low, high)
            schedule.append((max(1, int(round(interval * spec.rate))), int(rng.integers(0, len(buffers)))))
        return schedule

    # --------------------------------------------------------------- status io
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "loading": self._requested_revision > self._installed_revision
                and self._requested_revision > self._ready_revision,
                "pending_install": self._ready_revision > self._installed_revision,
                "missing": sorted(self._ready_missing | {
                    voice.spec.source for voice in self._ready_voices.values()
                    if any(isinstance(b, _StreamingRecording) and b.failed for b in voice.buffers)
                }),
                "active_voices": len(self._states),
                "gate": self._gate,
                "underrun_blocks": self._underrun_blocks,
                "rendered_blocks": self._rendered_blocks,
                "callback_ms": self._last_callback_seconds * 1000.0,
                "frame_cursor": self._frame_cursor,
                "voice_states": len(self._states),
                "decode_cache_bytes": self._cache_bytes,
                "decode_cache_files": len(self._decode_cache),
            }

    def wait_ready(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._ready_revision >= self._requested_revision:
                    return True
            time.sleep(0.005)
        return False

    # -------------------------------------------------------------- rendering
    def render(self, out: np.ndarray, *, music_playing: bool) -> bool:
        """Add ambient audio to ``out`` in place.

        ``out`` already contains the same processed/A-B music that previous
        versions wrote.  No operation runs at all while ambient is off/gated
        and fully faded, keeping that path sample-for-sample identical.
        """

        frames = int(out.shape[0])
        if frames <= 0:
            return False
        started = time.perf_counter()
        with self._lock:
            active_request = self._mix is not None and not self._suppressed
            wanted = active_request and (not self._follow or bool(music_playing))
            if not wanted and self._gate <= 0.0:
                if self._mix is None and self._states:
                    self._states.clear()
                    self._frame_cursor = 0
                return False
            # Empty desired lists are only installed while a mix is active.
            # When off, the gate fade itself shapes the old voices; keeping
            # their states lets a quick preview→applied handoff continue.
            if wanted and self._ready_revision == self._requested_revision > self._installed_revision:
                self._install_ready_locked()
                self._installed_revision = self._ready_revision
            work = self._ensure_work(frames)
            work.fill(0.0)
            mix = self._mix
            layers: dict[str, AmbientLayer] = {}
            master_gain = 1.0
            if mix is not None:
                layers = {layer.uid: layer for layer in mix.layers}
                master_gain = ui_gain(mix.master)
            any_solo = any(layer.solo and not layer.muted for layer in layers.values())
            had_voice = False
            removed: list[_VoiceState] = []
            for state in self._states:
                if state.spec.rate != self._rate:
                    continue
                layer = layers.get(state.spec.uid)
                if layer is None or mix is None:
                    target = state.gain
                else:
                    audible = (not layer.muted) and (not any_solo or layer.solo)
                    target = master_gain * ui_gain(layer.level) * self._timer_gain if audible else 0.0
                self._render_state(state, target, layers.get(state.spec.uid), frames, work)
                if state.gain > 1e-7:
                    had_voice = True
                if state.retire_pos >= state.retire_total >= 0 and state.retire_total > 0:
                    removed.append(state)
            for state in removed:
                try:
                    self._states.remove(state)
                except ValueError:
                    pass
            has_current_voice = any(state.spec.rate == self._rate for state in self._states)
            if has_current_voice:
                self._rendered_blocks += 1
            missed = {buffer for state in self._states for buffer in state.buffers
                      if isinstance(buffer, _StreamingRecording) and buffer.missed}
            if wanted and (not has_current_voice or missed):
                self._underrun_blocks += 1
            for buffer in missed:
                buffer.missed = False

            # Gate ramp is linear within each callback block.
            old_gate = self._gate
            step = frames / max(1.0, START_STOP_FADE_S * self._rate)
            if wanted:
                new_gate = min(1.0, old_gate + step)
            else:
                new_gate = max(0.0, old_gate - step)
            if old_gate != 1.0 or new_gate != 1.0:
                curve = self._gate_curve[:frames]
                np.multiply(self._ramp_unit[:frames], new_gate - old_gate, out=curve)
                curve += old_gate
                work[:, 0] *= curve
                work[:, 1] *= curve
            self._gate = new_gate
            if had_voice:
                self._add_with_headroom(out, work)
            self._frame_cursor += frames
            if not wanted and new_gate <= 0.0 and self._mix is None:
                self._states.clear()
                self._frame_cursor = 0
            self._last_callback_seconds = time.perf_counter() - started
            return bool(had_voice)

    def _ensure_work(self, frames: int) -> np.ndarray:
        if self._work.shape[0] < frames:
            self._work = np.empty((frames, 2), dtype=np.float32)
            self._gate_curve = np.empty(frames, dtype=np.float32)
            self._gain_curve = np.empty(frames, dtype=np.float32)
        if len(self._ramp_unit) != frames:
            # The curve spans one callback block exactly, regardless of block
            # size; rebuild only when PortAudio changes the block size.
            self._ramp_unit = np.arange(frames, dtype=np.float32) / float(frames)
        return self._work[:frames]

    def _install_ready_locked(self) -> None:
        ready = self._ready_voices
        transition = max(1, int(round(SCENE_FADE_S * self._rate)))
        used: set[str] = set()
        previous = {state.spec.uid: state for state in self._states if state.retire_pos < 0}
        new_states: list[_VoiceState] = []
        for state in self._states:
            prepared = ready.get(state.spec.uid)
            if prepared is not None and prepared.spec == state.spec and state.retire_pos < 0:
                # Retain the running cursor when only gain/pan/mute changed.
                used.add(state.spec.uid)
                new_states.append(state)
                continue
            if state.retire_pos < 0:
                state.retire_start = state.gain
                state.retire_pos = 0
                state.retire_total = transition
            if state.spec.rate == self._rate:
                new_states.append(state)
        for uid, prepared in ready.items():
            if uid in used:
                continue
            state = _VoiceState(
                spec=prepared.spec,
                buffers=prepared.buffers,
                schedule=prepared.schedule,
                fade_in_total=transition,
            )
            old = previous.get(uid)
            if (old is not None and old.spec.kind == prepared.spec.kind == "loop"
                    and old.spec.paths == prepared.spec.paths and state.buffers):
                elapsed = old.loop_cursor / old.spec.rate
                state.loop_cursor = round(elapsed * prepared.spec.rate) % len(state.buffers[0])
            if prepared.spec.kind == "noise":
                seed = zlib.crc32((uid + ":" + prepared.spec.source).encode("utf-8")) & 0xFFFFFFFF
                state.rng = np.random.default_rng(seed)
                if prepared.spec.source == "pink":
                    state.noise_zi = np.zeros(len(_PINK_A) - 1, dtype=np.float64)
                elif prepared.spec.source == "brown":
                    state.noise_zi = np.zeros(1, dtype=np.float64)
            elif prepared.spec.kind == "random":
                if state.schedule:
                    state.next_event_frame = self._frame_cursor + state.schedule[0][0]
            new_states.append(state)
        self._states = new_states

    def _render_state(
        self,
        state: _VoiceState,
        target: float,
        layer: AmbientLayer | None,
        frames: int,
        work: np.ndarray,
    ) -> None:
        rate = max(1, state.spec.rate)
        # Determine the effective gain at the start/end of this block.
        start_gain = state.gain
        if state.retire_pos >= 0 and state.retire_total > 0:
            next_pos = min(state.retire_total, state.retire_pos + frames)
            end_gain = state.retire_start * (1.0 - next_pos / state.retire_total)
            state.retire_pos = next_pos
        elif state.fade_in_pos < state.fade_in_total:
            next_pos = min(state.fade_in_total, state.fade_in_pos + frames)
            end_gain = target * (next_pos / state.fade_in_total)
            state.fade_in_pos = next_pos
        else:
            alpha = 1.0 - math.exp(-frames / max(1.0, SMOOTH_TAU_S * rate))
            end_gain = start_gain + (target - start_gain) * alpha
        state.gain = end_gain
        if max(abs(start_gain), abs(end_gain)) < 1e-9:
            # Silent states still advance loops/events, so unmute resumes in time.
            self._advance_without_audio(state, frames)
            return
        if layer is not None and state.retire_pos < 0:
            state.pan = layer.pan
        pan = state.pan / 100.0
        theta = (max(-1.0, min(1.0, pan)) + 1.0) * math.pi / 4.0
        left_gain = math.cos(theta)
        right_gain = math.sin(theta)
        curve: np.ndarray | None = None
        if abs(end_gain - start_gain) > 1e-10:
            curve = self._gain_curve[:frames]
            np.multiply(self._ramp_unit[:frames], end_gain - start_gain, out=curve)
            curve += start_gain
        if state.spec.kind == "noise":
            self._render_noise(state, frames, curve, start_gain, left_gain, right_gain, work)
        elif state.spec.kind == "random":
            self._render_random(state, frames, curve, start_gain, left_gain, right_gain, work)
        elif state.spec.kind == "loop" and state.buffers:
            buffer = state.buffers[0]
            total = len(buffer)
            if total <= 0:
                return
            offset = 0
            while offset < frames:
                count = min(frames - offset, total - state.loop_cursor)
                if count <= 0:
                    state.loop_cursor = 0
                    continue
                self._add_array(
                    work, offset, buffer[state.loop_cursor : state.loop_cursor + count],
                    start_gain, end_gain, curve, offset, left_gain, right_gain,
                )
                state.loop_cursor = (state.loop_cursor + count) % total
                offset += count
        if state.spec.kind == "random":
            # Event rendition already advances the shared frame-based schedule;
            # no separate cursor is needed here.
            pass

    def _curve_value(self, curve, start, end, index, frames):
        if curve is None:
            return start
        return float(curve[index])

    def _add_array(self, work, out_offset, samples, start_gain, end_gain, curve,
                   curve_offset, left_gain, right_gain) -> None:
        count = len(samples)
        stereo = samples.ndim == 2
        # Mono sources use an equal-power pan; stereo imports use balanced
        # power compensation so centre position is unity on both channels.
        lg = left_gain if not stereo else left_gain * math.sqrt(2.0)
        rg = right_gain if not stereo else right_gain * math.sqrt(2.0)
        if curve is None:
            if stereo:
                work[out_offset : out_offset + count, 0] += samples[:, 0] * (start_gain * lg)
                work[out_offset : out_offset + count, 1] += samples[:, 1] * (start_gain * rg)
            else:
                work[out_offset : out_offset + count, 0] += samples * (start_gain * lg)
                work[out_offset : out_offset + count, 1] += samples * (start_gain * rg)
            return
        gains = curve[curve_offset : curve_offset + count]
        if stereo:
            work[out_offset : out_offset + count, 0] += samples[:, 0] * (gains * lg)
            work[out_offset : out_offset + count, 1] += samples[:, 1] * (gains * rg)
        else:
            work[out_offset : out_offset + count, 0] += samples * (gains * lg)
            work[out_offset : out_offset + count, 1] += samples * (gains * rg)

    def _render_noise(self, state, frames, curve, start_gain, lg, rg, work) -> None:
        rng = state.rng
        assert rng is not None
        name = state.spec.source
        if name == "white":
            raw = rng.standard_normal(frames, dtype=np.float32)
        elif name == "pink":
            white = rng.standard_normal(frames)
            raw, state.noise_zi = lfilter(_PINK_B, _PINK_A, white, zi=state.noise_zi)
            raw = np.asarray(raw * _NOISE_SCALE["pink"], dtype=np.float32)
        else:
            white = rng.standard_normal(frames)
            raw, state.noise_zi = lfilter(_BROWN_B, _BROWN_A, white, zi=state.noise_zi)
            raw = np.asarray(raw * _NOISE_SCALE["brown"], dtype=np.float32)
        if name == "white":
            raw = np.asarray(raw * _NOISE_SCALE["white"], dtype=np.float32)
        if curve is None:
            work[:frames, 0] += raw * (start_gain * lg)
            work[:frames, 1] += raw * (start_gain * rg)
        else:
            work[:frames, 0] += raw * (curve * lg)
            work[:frames, 1] += raw * (curve * rg)

    def _render_random(self, state, frames, curve, start_gain, lg, rg, work) -> None:
        if not state.buffers or not state.schedule:
            return
        frame = self._frame_cursor
        offset = 0
        remaining = frames
        safety = 0
        while remaining > 0 and safety < frames + 8:
            safety += 1
            if not state.event_active:
                until = state.next_event_frame - frame
                if until >= remaining:
                    break
                if until > 0:
                    offset += until
                    remaining -= until
                    frame += until
                if not state.schedule:
                    break
                variant = state.schedule[state.event_index % len(state.schedule)][1] % len(state.buffers)
                state.event_variant = variant
                state.event_pos = 0
                state.event_active = True
                state.event_start_frame = state.next_event_frame
            buffer = state.buffers[state.event_variant]
            count = min(remaining, len(buffer) - state.event_pos)
            if count <= 0:
                state.event_active = False
                continue
            self._add_array(
                work, offset, buffer[state.event_pos : state.event_pos + count],
                start_gain, (start_gain if curve is None else start_gain),
                None if curve is None else curve, offset,
                lg, rg,
            )
            # When a gain curve is active _add_array indexes it relative to
            # block start, which ``offset`` already accounts for.
            state.event_pos += count
            offset += count
            remaining -= count
            frame += count
            if state.event_pos >= len(buffer):
                state.event_active = False
                state.event_index += 1
                delta = state.schedule[state.event_index % len(state.schedule)][0]
                state.next_event_frame = state.event_start_frame + delta
        # No separate cursor: state advances against the engine block clock.

    def _advance_without_audio(self, state: _VoiceState, frames: int) -> None:
        if state.spec.kind == "loop" and state.buffers:
            buffer = state.buffers[0]
            if len(buffer):
                state.loop_cursor = (state.loop_cursor + frames) % len(buffer)
                if isinstance(buffer, _StreamingRecording):
                    buffer.requested = state.loop_cursor
        elif state.spec.kind == "random":
            # Let the scheduler catch up when the voice becomes audible again.
            # Skipping elapsed event starts keeps the next event in the future.
            state.event_active = False
            frame = self._frame_cursor
            while frame + frames >= state.next_event_frame:
                if state.schedule:
                    state.event_index += 1
                    delta = state.schedule[state.event_index % len(state.schedule)][0]
                    state.next_event_frame += delta
                else:
                    break

    @staticmethod
    def _add_with_headroom(out: np.ndarray, ambient: np.ndarray) -> None:
        music_peak = float(np.max(np.abs(out))) if out.size else 0.0
        ambient_peak = float(np.max(np.abs(ambient))) if ambient.size else 0.0
        if ambient_peak <= 1e-9:
            return
        headroom = max(0.0, 1.0 - music_peak)
        scale = min(1.0, headroom / ambient_peak)
        if scale >= 1.0:
            out += ambient
        else:
            # Constrain only the ambient bus.  The music samples and their
            # gain remain untouched, and the sum can never exceed ±1.0.
            ambient *= scale
            out += ambient

    def render_offline(self, blocks: int, frames: int = 1024, *, music: np.ndarray | None = None) -> np.ndarray:
        """Testing/benchmark helper using the exact callback mixer."""

        result = np.empty((blocks * frames, 2), dtype=np.float32)
        for index in range(blocks):
            block = np.zeros((frames, 2), dtype=np.float32)
            if music is not None:
                start = index * frames
                if len(music) >= start + frames:
                    block[:] = music[start : start + frames]
            self.render(block, music_playing=True)
            result[index * frames : (index + 1) * frames] = block
        return result

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            self._queue.put(None)
            self._states.clear()
            self._ready_voices = {}
            self._mix = None
            self._decode_cache.clear()
            self._cache_bytes = 0
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=2.0)
