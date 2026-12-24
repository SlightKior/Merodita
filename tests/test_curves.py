from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from merodita.curves import (
    CurveError,
    correction_curve,
    parse_curve_file,
    parse_curve_text,
)
from merodita.dsp import design_minimum_phase_fir, fir_response_db

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def _asset(name: str) -> Path:
    return FIXTURES / name


def test_parse_sample_csv() -> None:
    parsed = parse_curve_file(_asset("Sennheiser HD 660S2.csv"))
    assert parsed.detected_header
    assert parsed.curve.f_min == pytest.approx(20.0)
    assert parsed.curve.f_max > 19000
    assert len(parsed.curve) > 600
    assert parsed.columns[:2] == ["frequency", "raw"]
    assert np.all(np.diff(parsed.curve.freq) > 0)


def test_parse_absolute_spl_file() -> None:
    parsed = parse_curve_file(_asset("Sennheiser HD 480 Pro L.csv"))
    assert parsed.curve.f_min == pytest.approx(10.0)
    assert np.max(parsed.curve.spl) > 80


def test_parse_semicolon_khz_text() -> None:
    text = "Frequency (kHz);SPL (dB)\n0.02;80\n0.1;84\n0.5;86\n1;85\n2;88\n"
    curve = parse_curve_text(text).curve
    assert curve.freq[0] == pytest.approx(20.0)
    assert curve.freq[-1] == pytest.approx(2000.0)
    assert curve.spl[0] == pytest.approx(80.0)


def test_parse_autoeq_result_selects_raw() -> None:
    text = (
        "frequency,raw,smoothed,error,equalization,parametric_eq,target\n"
        "20,80,79,1,2,3,78\n100,84,84,0,0,0,84\n1000,85,85,0,0,0,85\n"
    )
    parsed = parse_curve_text(text)
    assert parsed.columns[parsed.response_column] == "raw"
    assert parsed.curve.spl.tolist() == [80.0, 84.0, 85.0]


def test_parse_rew_style_text_with_comments() -> None:
    text = "* generated\nFrequency(Hz)  SPL(dB)  Phase(deg)\n20 72.0 -10\n100 84.0 -5\n1000 85.0 0\n"
    curve = parse_curve_text(text).curve
    assert curve.spl.tolist() == [72.0, 84.0, 85.0]


def test_reject_too_little_data() -> None:
    with pytest.raises(CurveError):
        parse_curve_text("frequency,raw\n1,2\n")


def test_correction_and_fir_match() -> None:
    source = parse_curve_file(_asset("Sennheiser HD 480 Pro L.csv")).curve
    target = parse_curve_file(_asset("Sennheiser HD 660S2.csv")).curve
    correction = correction_curve(source, target)
    assert correction.evaluate(1000.0) == pytest.approx(0.0, abs=0.02)
    assert correction.low_hz == pytest.approx(20.0)
    assert correction.high_hz == pytest.approx(source.f_max, rel=1e-9)

    fir = design_minimum_phase_fir(correction, 48000)
    assert len(fir) == 32768
    assert np.all(np.isfinite(fir))
    sample_freq = np.array([30, 50, 100, 200, 500, 1000, 3000, 8000, 15000], dtype=float)
    measured = fir_response_db(fir, 48000, sample_freq)
    expected = correction.evaluate(sample_freq)
    assert np.max(np.abs(measured - expected)) < 0.08
