from __future__ import annotations

import numpy as np

from merodita.audio_fx import (
    AudioFxSettings,
    apply_audio_fx,
    load_audio_fx,
    save_audio_fx,
    with_preset,
)
from merodita.db import Repository
from merodita.default_cover import ensure_default_cover, set_default_cover
from merodita.paths import AppPaths
from PIL import Image


def _stereo(sample_rate: int = 48000, seconds: float = 1.0) -> np.ndarray:
    t = np.arange(sample_rate * seconds) / sample_rate
    left = 0.2 * np.sin(2 * np.pi * 1000 * t)
    return np.stack([left, left * 0.5], axis=1).astype(np.float32)


def test_space_reverb_default_and_dry_wet_tail() -> None:
    from merodita.audio_fx import REVERB_PRESET_VALUES, REVERB_PRESETS
    default = AudioFxSettings()
    assert default.reverb_preset == "classroom"
    assert abs(default.reverb_mix - 0.18) < 1e-9
    assert default.reverb_enabled
    assert {key for key, _ in REVERB_PRESETS} >= set(REVERB_PRESET_VALUES)
    sample_rate = 48000
    dry = np.zeros((sample_rate, 2), dtype=np.float32)
    dry[100, :] = 0.5
    wet = apply_audio_fx(dry, sample_rate, AudioFxSettings(reverb_preset="bathroom", reverb_mix=0.5))
    assert np.isfinite(wet).all()
    assert np.max(np.abs(wet[200:, :])) > 0.0001
    dry_only = apply_audio_fx(dry, sample_rate, AudioFxSettings(reverb_preset="bathroom", reverb_mix=0.0))
    assert np.allclose(dry_only, dry)


def test_crossfeed_presets_and_persistence(tmp_path) -> None:
    default = AudioFxSettings(reverb_preset="off")
    assert not default.active
    standard = with_preset(default, "standard")
    assert standard.crossfeed_enabled
    assert standard.crossfeed_params == (-12.0, 0.4, 3200.0)
    manual = AudioFxSettings(crossfeed_preset="manual", crossfeed_level_db=-9.5, crossfeed_delay_ms=0.7, crossfeed_cutoff_hz=4200.0)
    path = tmp_path / "settings.ini"
    save_audio_fx(path, manual)
    assert load_audio_fx(path) == manual
    assert not np.array_equal(apply_audio_fx(_stereo(), 48000, standard), _stereo())


def test_crossfeed_adds_opposite_channel_and_is_stable() -> None:
    sample_rate = 48000
    t = np.arange(sample_rate) / sample_rate
    left_only = np.stack([0.2 * np.sin(2 * np.pi * 500 * t), np.zeros_like(t)], axis=1).astype(np.float32)
    fx = with_preset(AudioFxSettings(reverb_preset="off"), "standard")
    result = apply_audio_fx(left_only, sample_rate, fx)
    assert result.shape == left_only.shape
    assert np.isfinite(result).all()
    assert np.sqrt(np.mean(result[:, 1] ** 2)) > 0.001
    # The direct left signal remains present.
    assert np.max(np.abs(result[:, 0] - left_only[:, 0])) < 0.05


def test_balance_and_independent_trims() -> None:
    audio = np.full((4800, 2), 0.25, dtype=np.float32)
    fx = AudioFxSettings(balance=0.5, reverb_preset="off")
    result = apply_audio_fx(audio, 48000, fx)
    assert np.isclose(result[0, 0] / result[0, 1], 0.5, atol=1e-4)
    fx = AudioFxSettings(left_trim_db=6.0, right_trim_db=-6.0, reverb_preset="off")
    result = apply_audio_fx(audio, 48000, fx)
    assert np.isclose(result[0, 0] / result[0, 1], 10 ** (12 / 20), atol=1e-4)


def test_default_cover_is_editable(tmp_path) -> None:
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    default = ensure_default_cover(paths)
    assert default is not None and default.is_file()
    source = tmp_path / "custom.png"
    Image.new("RGB", (64, 64), (25, 80, 130)).save(source)
    changed = set_default_cover(paths, source)
    assert changed == default
    with Image.open(changed) as image:
        assert image.size == (64, 64)


def test_play_count_is_persisted(tmp_path) -> None:
    repo = Repository(tmp_path / "merodita.db")
    track = repo.add_track(tmp_path / "song.flac", "Song", "Artist", "Album", 1000, 48000, 2, "FLAC")
    assert track.play_count == 0
    assert repo.increment_play_count(track.id) == 1
    assert repo.increment_play_count(track.id) == 2
    assert repo.get_track(track.id).play_count == 2
    repo.close()
