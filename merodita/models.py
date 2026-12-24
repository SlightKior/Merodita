"""数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Photo:
    id: int
    path: str
    name: str
    width: int
    height: int
    has_alpha: bool
    sha256: str = ""


@dataclass
class Cover:
    id: int
    path: str
    name: str
    width: int
    height: int
    sha256: str = ""


@dataclass
class Headphone:
    id: int
    name: str
    curve_path: str
    point_count: int
    f_min: float
    f_max: float
    measurement_source: str = ""
    notes: str = ""
    photo: Optional[Photo] = None

    @property
    def photo_id(self) -> Optional[int]:
        return self.photo.id if self.photo else None


@dataclass
class Track:
    id: int
    path: str
    title: str
    artist: str = ""
    album: str = ""
    duration_ms: int = 0
    sample_rate: int = 0
    channels: int = 0
    codec: str = ""
    cover: Optional[Cover] = None
    favorite: bool = False
    play_count: int = 0
    added_at: str = ""

    @property
    def cover_id(self) -> Optional[int]:
        return self.cover.id if self.cover else None


@dataclass
class Playlist:
    id: int
    name: str
    created_at: str = ""


@dataclass
class SegmentDraft:
    start_ms: int
    end_ms: int
    target_id: Optional[int] = None
    manual_gain_db: float = 0.0

    def copy(self) -> "SegmentDraft":
        return SegmentDraft(
            self.start_ms, self.end_ms, self.target_id, self.manual_gain_db
        )


@dataclass
class Segment:
    id: int
    scene_id: int
    start_ms: int
    end_ms: int
    target_id: Optional[int] = None
    manual_gain_db: float = 0.0
    position: int = 0

    def to_draft(self) -> SegmentDraft:
        return SegmentDraft(
            self.start_ms, self.end_ms, self.target_id, self.manual_gain_db
        )


@dataclass
class Scene:
    id: int
    track_id: int
    source_id: Optional[int] = None
    crossfade_ms: int = 30
    segments: list[Segment] = field(default_factory=list)

    def drafts(self) -> list[SegmentDraft]:
        return [seg.to_draft() for seg in self.segments]


@dataclass
class CurveInfo:
    f_min: float
    f_max: float
    point_count: int


class MeroditaError(Exception):
    """用户可以读懂的错误。"""
