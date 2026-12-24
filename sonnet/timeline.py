"""时间段与播放时间辅助函数。"""

from __future__ import annotations

import re

from .models import SegmentDraft

MAX_MANUAL_GAIN_DB = 18.0


def merge_adjacent(segments: list[SegmentDraft]) -> list[SegmentDraft]:
    if not segments:
        return []
    merged: list[SegmentDraft] = [segments[0].copy()]
    for segment in segments[1:]:
        last = merged[-1]
        if (
            last.target_id == segment.target_id
            and abs(last.manual_gain_db - segment.manual_gain_db) < 1e-9
            and last.end_ms == segment.start_ms
        ):
            last.end_ms = segment.end_ms
        else:
            merged.append(segment.copy())
    return merged


def canonical_segments(
    segments: list[SegmentDraft], duration_ms: int, fill_target_id: int | None = None
) -> list[SegmentDraft]:
    duration_ms = max(1, int(duration_ms))
    if not segments:
        return [SegmentDraft(0, duration_ms, fill_target_id)]

    ordered = sorted(segments, key=lambda item: (item.start_ms, item.end_ms))
    result: list[SegmentDraft] = []
    cursor = 0
    last_target: int | None = fill_target_id
    last_gain = 0.0
    for segment in ordered:
        start = max(0, min(duration_ms, int(segment.start_ms)))
        end = max(0, min(duration_ms, int(segment.end_ms)))
        if end <= start:
            continue
        if start > cursor:
            result.append(SegmentDraft(cursor, start, last_target, last_gain))
        if start < cursor:
            start = cursor
        if end <= start:
            continue
        result.append(
            SegmentDraft(start, end, segment.target_id, segment.manual_gain_db)
        )
        last_target = segment.target_id
        last_gain = segment.manual_gain_db
        cursor = end
        if cursor >= duration_ms:
            break
    if cursor < duration_ms:
        result.append(SegmentDraft(cursor, duration_ms, last_target, last_gain))
    if not result:
        return [SegmentDraft(0, duration_ms, fill_target_id)]
    # 不合并相邻且目标相同的段落。用户主动切分出来的边界需要保留，
    # 这样之后还能单独修改其中一段，而不是切分后立刻被合并回去。
    return result


def split_at(segments: list[SegmentDraft], at_ms: int) -> list[SegmentDraft]:
    result: list[SegmentDraft] = []
    at_ms = int(at_ms)
    for segment in segments:
        if segment.start_ms < at_ms < segment.end_ms:
            result.append(
                SegmentDraft(
                    segment.start_ms,
                    at_ms,
                    segment.target_id,
                    segment.manual_gain_db,
                )
            )
            result.append(
                SegmentDraft(
                    at_ms,
                    segment.end_ms,
                    segment.target_id,
                    segment.manual_gain_db,
                )
            )
        else:
            result.append(segment.copy())
    return result


def set_range_target(
    segments: list[SegmentDraft],
    duration_ms: int,
    start_ms: int,
    end_ms: int,
    target_id: int | None,
) -> list[SegmentDraft]:
    duration_ms = max(1, int(duration_ms))
    start_ms = max(0, min(duration_ms, int(start_ms)))
    end_ms = max(0, min(duration_ms, int(end_ms)))
    if end_ms <= start_ms:
        raise ValueError("结束时间必须晚于开始时间")
    if end_ms - start_ms < 2:
        raise ValueError("时间段太短")
    base = canonical_segments(segments, duration_ms)
    base = split_at(base, start_ms)
    base = split_at(base, end_ms)
    result: list[SegmentDraft] = []
    for segment in base:
        if segment.start_ms >= start_ms and segment.end_ms <= end_ms:
            result.append(
                SegmentDraft(
                    segment.start_ms,
                    segment.end_ms,
                    target_id,
                    segment.manual_gain_db,
                )
            )
        else:
            result.append(segment.copy())
    return canonical_segments(result, duration_ms)


def set_range_loudness(
    segments: list[SegmentDraft],
    duration_ms: int,
    start_ms: int,
    end_ms: int,
    gain_db: float,
) -> list[SegmentDraft]:
    """对时间范围内所有段落叠加手动响度增益，保留各段目标耳机。

    gain_db 是自动等响度匹配之后的额外增益。返回的段落可能在该范围的
    起止点被切开，未覆盖区域的响度设置保持不变。
    """
    duration_ms = max(1, int(duration_ms))
    start_ms = max(0, min(duration_ms, int(start_ms)))
    end_ms = max(0, min(duration_ms, int(end_ms)))
    if end_ms <= start_ms:
        raise ValueError("结束时间必须晚于开始时间")
    if end_ms - start_ms < 2:
        raise ValueError("时间段太短")
    gain = max(-MAX_MANUAL_GAIN_DB, min(MAX_MANUAL_GAIN_DB, float(gain_db)))
    base = canonical_segments(segments, duration_ms)
    split = split_at(split_at(base, start_ms), end_ms)
    result: list[SegmentDraft] = []
    changed = False
    for segment in split:
        inside = segment.start_ms >= start_ms and segment.end_ms <= end_ms
        if inside and abs(segment.manual_gain_db - gain) > 1e-9:
            changed = True
            result.append(
                SegmentDraft(
                    segment.start_ms,
                    segment.end_ms,
                    segment.target_id,
                    gain,
                )
            )
        else:
            result.append(segment.copy())
    if not changed:
        return base
    return canonical_segments(result, duration_ms)


def remove_segment(
    segments: list[SegmentDraft], duration_ms: int, index: int
) -> list[SegmentDraft]:
    base = canonical_segments(segments, duration_ms)
    if index < 0 or index >= len(base):
        return base
    if len(base) == 1:
        return [SegmentDraft(0, duration_ms, None)]
    removed = base.pop(index)
    if index > 0:
        base[index - 1].end_ms = removed.end_ms
    else:
        base[0].start_ms = 0
    return canonical_segments(base, duration_ms)


def segment_index_at(segments: list[SegmentDraft], at_ms: int) -> int:
    if not segments:
        return -1
    at_ms = int(at_ms)
    for index, segment in enumerate(segments):
        if segment.start_ms <= at_ms < segment.end_ms:
            return index
    if at_ms >= segments[-1].end_ms:
        return len(segments) - 1
    return 0


def format_timecode(milliseconds: int, *, compact: bool = False) -> str:
    milliseconds = max(0, int(round(milliseconds)))
    total_seconds, millis = divmod(milliseconds, 1000)
    minutes, seconds = divmod(total_seconds, 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        if compact and millis == 0:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{hours}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    if compact:
        return f"{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def parse_timecode(text: str) -> int:
    value = text.strip().replace("：", ":")
    if not value:
        raise ValueError("请输入时间")
    match = re.fullmatch(r"(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)", value)
    if not match:
        raise ValueError("时间格式应为 分:秒.毫秒")
    groups = match.groups()
    number = float(groups[-1])
    if groups[0] is not None and groups[1] is not None:
        hours = int(groups[0])
        minutes = int(groups[1])
        seconds = number
    elif groups[0] is not None:
        hours = 0
        minutes = int(groups[0])
        seconds = number
    else:
        hours = 0
        minutes = 0
        seconds = number
    if minutes >= 60 or seconds >= 60:
        raise ValueError("分钟和秒必须小于 60")
    return int(round((hours * 3600 + minutes * 60 + seconds) * 1000))
