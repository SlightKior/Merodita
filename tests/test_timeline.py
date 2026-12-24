from __future__ import annotations

import pytest

from merodita.models import SegmentDraft
from merodita.timeline import (
    canonical_segments,
    format_timecode,
    parse_timecode,
    remove_segment,
    segment_index_at,
    set_range_loudness,
    set_range_target,
    split_at,
)


def test_canonical_fills_gaps_and_clamps() -> None:
    segments = [SegmentDraft(1000, 2000, 1), SegmentDraft(4000, 9000, 2)]
    cleaned = canonical_segments(segments, 6000, fill_target_id=None)
    assert [(item.start_ms, item.end_ms, item.target_id) for item in cleaned] == [
        (0, 1000, None),
        (1000, 2000, 1),
        (2000, 4000, 1),
        (4000, 6000, 2),
    ]
    gained = canonical_segments(
        [SegmentDraft(1000, 2000, 1, 2.5), SegmentDraft(4000, 9000, 2, -1.0)],
        6000,
    )
    assert [item.manual_gain_db for item in gained] == [0.0, 2.5, 2.5, -1.0]


def test_split_keeps_explicit_boundary() -> None:
    segments = [SegmentDraft(0, 10000, 2)]
    split = split_at(segments, 4000)
    assert [(item.start_ms, item.end_ms) for item in split] == [(0, 4000), (4000, 10000)]
    cleaned = canonical_segments(split, 10000)
    assert len(cleaned) == 2


def test_set_range_target_creates_and_splits() -> None:
    segments = [SegmentDraft(0, 10000, None)]
    updated = set_range_target(segments, 10000, 2000, 5000, 3)
    assert [(item.start_ms, item.end_ms, item.target_id) for item in updated] == [
        (0, 2000, None),
        (2000, 5000, 3),
        (5000, 10000, None),
    ]
    rebuilt = canonical_segments(updated, 10000)
    assert rebuilt == updated


def test_manual_gain_is_split_and_preserved_across_timeline_operations() -> None:
    segments = [SegmentDraft(0, 10000, 2)]
    updated = set_range_loudness(segments, 10000, 2000, 5000, 3.0)
    assert [(item.start_ms, item.end_ms, item.target_id, item.manual_gain_db) for item in updated] == [
        (0, 2000, 2, 0.0),
        (2000, 5000, 2, 3.0),
        (5000, 10000, 2, 0.0),
    ]
    # 改变覆盖区间的目标耳机时，不丢掉区间响度。
    retargeted = set_range_target(updated, 10000, 2000, 5000, 3)
    assert [(item.target_id, item.manual_gain_db) for item in retargeted] == [
        (2, 0.0),
        (3, 3.0),
        (2, 0.0),
    ]
    # 切分后两边继承同一个响度。
    split = split_at(updated, 3500)
    assert [(item.start_ms, item.end_ms, item.manual_gain_db) for item in split] == [
        (0, 2000, 0.0),
        (2000, 3500, 3.0),
        (3500, 5000, 3.0),
        (5000, 10000, 0.0),
    ]


def test_range_loudness_preserves_targets_and_skips_redundant_splits() -> None:
    segments = [
        SegmentDraft(0, 4000, 1, 3.0),
        SegmentDraft(4000, 8000, 2, -2.0),
    ]
    updated = set_range_loudness(segments, 8000, 2000, 6000, 4.5)
    assert [(item.start_ms, item.end_ms, item.target_id, item.manual_gain_db) for item in updated] == [
        (0, 2000, 1, 3.0),
        (2000, 4000, 1, 4.5),
        (4000, 6000, 2, 4.5),
        (6000, 8000, 2, -2.0),
    ]
    unchanged = set_range_loudness(updated, 8000, 2500, 3500, 4.5)
    assert unchanged == updated
    clamped = set_range_loudness(segments, 8000, 0, 1000, 99.0)
    assert clamped[0].manual_gain_db == 18.0


def test_remove_segment_extends_previous() -> None:
    segments = [
        SegmentDraft(0, 2000, 1),
        SegmentDraft(2000, 5000, None),
        SegmentDraft(5000, 9000, 2),
    ]
    updated = remove_segment(segments, 9000, 1)
    assert [(item.start_ms, item.end_ms, item.target_id) for item in updated] == [
        (0, 5000, 1),
        (5000, 9000, 2),
    ]


def test_segment_index_at_boundaries() -> None:
    segments = [SegmentDraft(0, 2000, 1), SegmentDraft(2000, 5000, 2)]
    assert segment_index_at(segments, 0) == 0
    assert segment_index_at(segments, 2000) == 1
    assert segment_index_at(segments, 4999) == 1
    assert segment_index_at(segments, 9999) == 1


def test_timecode_roundtrip() -> None:
    assert parse_timecode("00:05.000") == 5000
    assert parse_timecode("1:02:03.5") == 3723500
    assert format_timecode(3723500) == "1:02:03.500"
    assert format_timecode(3661000, compact=True) == "1:01:01"
    with pytest.raises(ValueError):
        parse_timecode("75")
