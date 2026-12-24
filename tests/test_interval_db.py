from __future__ import annotations

from pathlib import Path

from merodita.db import Repository
from merodita.models import SegmentDraft


def test_scene_persists_manual_interval_loudness(tmp_path: Path) -> None:
    db_path = tmp_path / "merodita.db"
    repo = Repository(db_path)
    track = repo.add_track(
        tmp_path / "track.flac", "Track", "", "", 12000, 48000, 2, "FLAC"
    )
    scene = repo.ensure_scene(track.id, track.duration_ms)
    segments = [
        SegmentDraft(0, 4000, None, 2.5),
        SegmentDraft(4000, 9000, None, -3.0),
        SegmentDraft(9000, 12000, None, 0.0),
    ]
    saved = repo.save_scene(
        scene.id, track.id, None, 30, segments, track.duration_ms
    )
    assert [(seg.start_ms, seg.end_ms, seg.manual_gain_db) for seg in saved.segments] == [
        (0, 4000, 2.5),
        (4000, 9000, -3.0),
        (9000, 12000, 0.0),
    ]
    repo.close()

    reopened = Repository(db_path)
    loaded = reopened.get_scene(track.id)
    assert loaded is not None
    assert [(seg.start_ms, seg.end_ms, seg.manual_gain_db) for seg in loaded.segments] == [
        (0, 4000, 2.5),
        (4000, 9000, -3.0),
        (9000, 12000, 0.0),
    ]
    reopened.close()
