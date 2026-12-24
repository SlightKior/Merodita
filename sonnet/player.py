"""音频输出引擎。"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
import sounddevice as sd


class AudioDeviceError(RuntimeError):
    pass


@dataclass(frozen=True)
class OutputDevice:
    index: int
    name: str
    host_api: str
    sample_rate: int
    is_default: bool = False

    @property
    def label(self) -> str:
        suffix = "  默认" if self.is_default else ""
        return f"{self.name}  [{self.host_api}]{suffix}"


def _host_api_names() -> list[str]:
    try:
        return [str(item.get("name", "")) for item in sd.query_hostapis()]
    except Exception:
        return []


def _default_output_index() -> int | None:
    try:
        default = sd.default.device
    except Exception:
        return None
    try:
        candidate = default[1]
    except (TypeError, IndexError, KeyError):
        candidate = None
    if isinstance(candidate, int) and candidate >= 0:
        return int(candidate)
    if isinstance(default, (list, tuple)):
        if len(default) >= 2 and isinstance(default[1], int) and default[1] >= 0:
            return int(default[1])
        return None
    if isinstance(default, int) and default >= 0:
        return int(default)
    return None


def list_output_devices() -> list[OutputDevice]:
    try:
        devices = sd.query_devices()
        host_apis = sd.query_hostapis()
    except Exception:
        return []
    system_default = _default_output_index()
    default_index = system_default
    preferred_wasapi_default: int | None = None
    for host_index, host in enumerate(host_apis):
        name = str(host.get("name", "")).lower()
        if "wasapi" in name:
            candidate = host.get("default_output_device", -1)
            if isinstance(candidate, int) and candidate >= 0:
                preferred_wasapi_default = candidate
                break
    # WASAPI 共享模式在部分设备上会被固定到很高的采样率，默认优先系统输出。
    # 只有在 WASAPI 设备的采样率不高于 96 kHz 时，才把它作为默认设备。
    if preferred_wasapi_default is not None and 0 <= preferred_wasapi_default < len(devices):
        wasapi_rate = float(devices[preferred_wasapi_default].get("default_samplerate", 0) or 0)
        if 0 < wasapi_rate <= 96000:
            default_index = preferred_wasapi_default

    result: list[OutputDevice] = []
    for index, device in enumerate(devices):
        if int(device.get("max_output_channels", 0)) < 2:
            continue
        host_index = int(device.get("hostapi", 0))
        host_name = (
            str(host_apis[host_index].get("name", "音频"))
            if 0 <= host_index < len(host_apis)
            else "音频"
        )
        rate = int(round(float(device.get("default_samplerate", 0) or 0)))
        if rate <= 0:
            rate = 48000
        result.append(
            OutputDevice(
                index=index,
                name=str(device.get("name", "输出设备")),
                host_api=host_name,
                sample_rate=rate,
                is_default=index == default_index,
            )
        )
    if result and not any(item.is_default for item in result):
        result[0] = OutputDevice(
            index=result[0].index,
            name=result[0].name,
            host_api=result[0].host_api,
            sample_rate=result[0].sample_rate,
            is_default=True,
        )
    return result


def default_output_device() -> OutputDevice | None:
    devices = list_output_devices()
    for device in devices:
        if device.is_default:
            return device
    return devices[0] if devices else None


def find_output_device(device_index: int | None) -> OutputDevice | None:
    if device_index is None:
        return default_output_device()
    for device in list_output_devices():
        if device.index == device_index:
            return device
    return default_output_device()


class PlaybackEngine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._processed: np.ndarray | None = None
        self._dry: np.ndarray | None = None
        self._rate = 48000
        self._device: int | None = None
        self._stream: sd.OutputStream | None = None
        self._position = 0
        self._playing = False
        self._finished = False
        self._volume = 0.85
        self._ab_target = 0  # 0 为补偿，1 为原声
        self._ab_mix = 0.0
        self._last_error: str | None = None

    @property
    def ready(self) -> bool:
        return self._processed is not None and self._dry is not None

    @property
    def playing(self) -> bool:
        with self._lock:
            return self._playing

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._finished

    @property
    def original_mode(self) -> bool:
        with self._lock:
            return self._ab_target == 1

    @property
    def sample_rate(self) -> int:
        with self._lock:
            return int(self._rate)

    @property
    def duration_frames(self) -> int:
        with self._lock:
            if self._processed is None:
                return 0
            return int(self._processed.shape[0])

    @property
    def duration_ms(self) -> int:
        with self._lock:
            if self._processed is None:
                return 0
            return int(round(self._processed.shape[0] / self._rate * 1000.0))

    @property
    def position_frames(self) -> int:
        with self._lock:
            return int(self._position)

    @property
    def position_ms(self) -> int:
        with self._lock:
            return int(round(self._position / self._rate * 1000.0))

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error

    def set_buffers(
        self,
        processed: np.ndarray,
        dry: np.ndarray,
        sample_rate: int,
        device: int | None,
    ) -> None:
        with self._lock:
            self._close_stream_locked()
            self._processed = np.ascontiguousarray(processed, dtype=np.float32)
            self._dry = np.ascontiguousarray(dry, dtype=np.float32)
            self._rate = int(sample_rate)
            self._device = device
            self._position = 0
            self._playing = False
            self._finished = False
            self._ab_target = 0
            self._ab_mix = 0.0
            self._last_error = None

    def clear(self) -> None:
        with self._lock:
            self._close_stream_locked()
            self._processed = None
            self._dry = None
            self._position = 0
            self._playing = False
            self._finished = False
            self._ab_target = 0
            self._ab_mix = 0.0

    def set_device(self, device: int | None) -> None:
        with self._lock:
            if self._device == device:
                return
            self._close_stream_locked()
            self._device = device

    def set_volume(self, volume: float) -> None:
        with self._lock:
            self._volume = max(0.0, min(1.0, float(volume)))

    def seek_ms(self, position_ms: int) -> None:
        with self._lock:
            if self._processed is None:
                return
            frames = int(round(max(0, position_ms) / 1000.0 * self._rate))
            self._position = max(0, min(int(self._processed.shape[0]), frames))
            self._finished = False

    def seek_frames(self, position: int) -> None:
        with self._lock:
            if self._processed is None:
                return
            self._position = max(0, min(int(self._processed.shape[0]), int(position)))
            self._finished = False

    def play(self) -> None:
        with self._lock:
            if not self.ready:
                return
            if self._position >= self.duration_frames:
                self._position = 0
            self._finished = False
            if self._stream is None:
                self._open_stream_locked()
            if self._stream is not None:
                try:
                    if not self._stream.active:
                        self._stream.start()
                except Exception as exc:
                    self._close_stream_locked()
                    raise AudioDeviceError("无法启动音频输出") from exc
            self._playing = True

    def pause(self) -> None:
        with self._lock:
            self._playing = False

    def stop(self) -> None:
        with self._lock:
            self._playing = False
            self._position = 0
            self._finished = False
            self._ab_target = 0
            self._ab_mix = 0.0

    def set_original(self, original: bool) -> None:
        with self._lock:
            self._ab_target = 1 if original else 0

    def toggle_original(self) -> bool:
        with self._lock:
            self._ab_target = 0 if self._ab_target == 1 else 1
            return self._ab_target == 1

    def _open_stream_locked(self) -> None:
        try:
            stream = sd.OutputStream(
                device=self._device,
                samplerate=self._rate,
                channels=2,
                dtype="float32",
                callback=self._callback,
                blocksize=2048,
                latency="high",
            )
            stream.start()
        except Exception as exc:
            self._stream = None
            self._last_error = str(exc)
            raise AudioDeviceError("无法打开音频输出设备，请检查系统输出设置") from exc
        self._stream = stream

    def _close_stream_locked(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _callback(self, outdata, frames, time_info, status) -> None:
        # 回调里只做读取和线性混音，不做卷积和磁盘操作。
        try:
            with self._lock:
                outdata.fill(0)
                if not self._playing or self._processed is None or self._dry is None:
                    return
                total = int(self._processed.shape[0])
                position = int(self._position)
                if position >= total:
                    self._playing = False
                    self._finished = True
                    return

                available = min(int(frames), total - position)
                processed = self._processed[position : position + available]
                dry = self._dry[position : position + available]

                target_mix = float(self._ab_target)
                fade_frames = max(1, int(self._rate * 0.025))
                start_mix = self._ab_mix
                if target_mix > start_mix:
                    end_mix = min(1.0, start_mix + frames / fade_frames)
                elif target_mix < start_mix:
                    end_mix = max(0.0, start_mix - frames / fade_frames)
                else:
                    end_mix = target_mix

                if start_mix <= 0.0 and end_mix <= 0.0:
                    outdata[:available] = processed
                elif start_mix >= 1.0 and end_mix >= 1.0:
                    outdata[:available] = dry
                else:
                    weights = np.linspace(start_mix, end_mix, available, endpoint=False, dtype=np.float32)
                    weights = weights[:, None]
                    outdata[:available] = processed * (1.0 - weights) + dry * weights
                self._ab_mix = end_mix

                if self._volume != 1.0:
                    np.multiply(outdata, self._volume, out=outdata)
                np.clip(outdata, -1.0, 1.0, out=outdata)

                self._position = position + available
                if available < frames:
                    self._position = total
                    self._playing = False
                    self._finished = True
        except Exception as exc:  # 不让回调异常打断 PortAudio
            try:
                outdata.fill(0)
            except Exception:
                pass
            self._last_error = str(exc)
            self._playing = False

    def close(self) -> None:
        with self._lock:
            self._playing = False
            self._close_stream_locked()
