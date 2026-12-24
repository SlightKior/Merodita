from __future__ import annotations

import numpy as np

from merodita.player import PlaybackEngine


def test_callback_mixes_ab_and_advances() -> None:
    sample_rate = 48000
    frames = 6000
    processed = np.full((frames, 2), 0.2, dtype=np.float32)
    dry = np.full((frames, 2), 0.4, dtype=np.float32)
    engine = PlaybackEngine()
    engine.set_buffers(processed, dry, sample_rate, None)
    engine.set_volume(1.0)
    engine._playing = True
    out = np.zeros((1000, 2), dtype=np.float32)
    engine._callback(out, 1000, None, None)
    assert np.allclose(out, 0.2)
    assert engine.position_frames == 1000

    engine.set_original(True)
    engine._callback(out, 1000, None, None)
    assert out[0, 0] >= 0.2
    assert out[-1, 0] > 0.2
    assert out[-1, 0] <= 0.4
    engine._callback(out, 1000, None, None)
    assert out[0, 0] > 0.36
    assert out[-1, 0] > 0.3999
    engine._callback(out, 1000, None, None)
    assert np.allclose(out, 0.4)
    assert engine.position_frames == 4000

    engine.seek_frames(frames - 200)
    engine._playing = True
    out = np.zeros((500, 2), dtype=np.float32)
    engine._callback(out, 500, None, None)
    assert engine.finished
    assert not engine.playing
    assert np.allclose(out[200:], 0.0)


def test_callback_volume() -> None:
    frames = 1000
    data = np.full((frames, 2), 0.5, dtype=np.float32)
    engine = PlaybackEngine()
    engine.set_buffers(data, data, 48000, None)
    engine.set_volume(0.5)
    engine._playing = True
    out = np.zeros((200, 2), dtype=np.float32)
    engine._callback(out, 200, None, None)
    assert np.allclose(out, 0.25)
