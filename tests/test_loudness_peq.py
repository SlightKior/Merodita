from __future__ import annotations

import dataclasses

import numpy as np

from merodita.loudness import integrated_loudness, loudness_match_gain
from merodita.manual_eq import (
    BAND_COUNT,
    ManualEq,
    apply_manual_eq,
    default_manual_eq,
    load_manual_eq,
    manual_eq_active,
    manual_eq_from_dict,
    manual_eq_to_dict,
    save_manual_eq,
)


def _sine(frequency: float, sample_rate: int = 48000, seconds: float = 3.0) -> np.ndarray:
    t = np.arange(int(sample_rate * seconds)) / sample_rate
    return (0.25 * np.sin(2.0 * np.pi * frequency * t)).astype(np.float32)


def test_k_weighted_loudness_tracks_level() -> None:
    sample_rate = 48000
    t = np.arange(sample_rate * 4) / sample_rate
    signal = np.stack([0.2 * np.sin(2.0 * np.pi * 997.0 * t)] * 2, axis=1)
    loud = integrated_loudness(signal, sample_rate)
    quiet = integrated_loudness(signal * 0.5, sample_rate)
    assert loud is not None and quiet is not None
    assert abs((quiet - loud) - (-6.0206)) < 0.03


def test_loudness_match_gain_accepts_measured_reference() -> None:
    sample_rate = 48000
    dry = _sine(1000.0)
    processed = dry * 0.5
    measured = integrated_loudness(dry, sample_rate)
    assert measured is not None
    assert loudness_match_gain(dry, processed, sample_rate, reference_lufs=measured) == loudness_match_gain(
        dry, processed, sample_rate
    )


def test_loudness_match_gain_aligns_levels() -> None:
    sample_rate = 48000
    dry = _sine(1000.0)
    processed = dry * 0.5
    gain, reference, current = loudness_match_gain(dry, processed, sample_rate)
    assert reference is not None and current is not None
    assert abs(gain - 6.0206) < 0.05
    assert abs(integrated_loudness(processed * 10 ** (gain / 20), sample_rate) - reference) < 0.05


def test_manual_eq_is_sixteen_bands_and_round_trips(tmp_path) -> None:
    default = default_manual_eq()
    assert len(default.bands) == BAND_COUNT
    assert not manual_eq_active(default)

    band = dataclasses.replace(default.bands[9], gain_db=6.0, q=2.0)
    eq = dataclasses.replace(
        default,
        preamp_db=-3.0,
        bands=default.bands[:9] + (band,) + default.bands[10:],
    )
    assert manual_eq_active(eq)
    restored = manual_eq_from_dict(manual_eq_to_dict(eq))
    assert restored == eq

    settings_path = tmp_path / "settings.ini"
    save_manual_eq(settings_path, eq)
    assert load_manual_eq(settings_path) == eq


def test_manual_eq_peq_changes_its_band() -> None:
    default = default_manual_eq()
    band = dataclasses.replace(default.bands[9], gain_db=6.0, q=2.0)
    eq = dataclasses.replace(
        default,
        bands=default.bands[:9] + (band,) + default.bands[10:],
    )
    low = apply_manual_eq(_sine(100.0), eq, 48000)
    low_dry = _sine(100.0)
    target = apply_manual_eq(_sine(1250.0), eq, 48000)
    target_dry = _sine(1250.0)

    def gain(audio: np.ndarray, dry: np.ndarray) -> float:
        return 20.0 * np.log10(np.sqrt(np.mean(audio**2)) / np.sqrt(np.mean(dry**2)))

    assert abs(gain(low, low_dry)) < 0.3
    assert gain(target, target_dry) > 4.0
