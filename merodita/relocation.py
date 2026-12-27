"""找回被移动或改名文件夹中的曲目文件，不移动用户的任何文件。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .db import Repository
from .models import Track


@dataclass
class RelocatedTrack:
    track_id: int
    title: str
    old_path: str
    new_path: str


@dataclass
class MergedTrack:
    duplicate_id: int
    kept_id: int
    title: str
    path: str


@dataclass
class RelocationResult:
    relocated: list[RelocatedTrack] = field(default_factory=list)
    merged: list[MergedTrack] = field(default_factory=list)
    not_found: list[int] = field(default_factory=list)
    scanned_roots: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> int:
        return len(self.relocated) + len(self.merged)


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path))).casefold()


def _nearest_search_root(track: Track) -> Path | None:
    """Find the nearest existing parent, but never scan an entire drive implicitly."""

    path = Path(track.path).parent
    while True:
        try:
            if path.is_dir():
                if path.parent == path:
                    return None
                return path
        except OSError:
            pass
        if path.parent == path:
            return None
        path = path.parent


def _collapse_roots(roots: Iterable[Path]) -> list[Path]:
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            key = _norm(root)
            if key not in seen and root.is_dir():
                seen.add(key)
                unique.append(root.absolute())
        except OSError:
            continue
    unique.sort(key=lambda item: (len(item.parts), _norm(item)))
    result: list[Path] = []
    for root in unique:
        key = _norm(root)
        if any(key == _norm(parent) or key.startswith(_norm(parent) + os.sep) for parent in result):
            continue
        result.append(root)
    return result


def _duration_ms(path: Path) -> int | None:
    try:
        import soundfile as sf

        info = sf.info(str(path))
        if info.samplerate <= 0 or info.frames <= 0:
            return None
        return int(round(info.frames / info.samplerate * 1000.0))
    except Exception:
        return None


def relocate_missing_tracks(
    repository: Repository,
    *,
    extra_roots: Iterable[Path | str] = (),
    should_cancel: Callable[[], bool] | None = None,
) -> RelocationResult:
    """Reconnect missing database rows to files with the same name and duration.

    The database keeps track ids, favorites, play counts, scenes, playlists and
    lyrics.  Files are only inspected; nothing is moved, renamed or deleted.
    Already referenced paths are never assigned to a second track.
    """

    result = RelocationResult()
    tracks = repository.list_tracks()
    missing = [track for track in tracks if not Path(track.path).is_file()]
    if not missing:
        return result
    targets: dict[str, list[Track]] = {}
    for track in missing:
        targets.setdefault(Path(track.path).name.casefold(), []).append(track)
    used_by_path = {
        _norm(track.path): track for track in tracks if Path(track.path).is_file()
    }
    roots: list[Path] = []
    for root in extra_roots:
        candidate = Path(root).expanduser()
        if candidate.is_dir():
            roots.append(candidate)
    for track in missing:
        root = _nearest_search_root(track)
        if root is not None:
            roots.append(root)
    roots = _collapse_roots(roots)
    result.scanned_roots = [str(root) for root in roots]
    candidates: dict[str, list[Path]] = {}
    for root in roots:
        try:
            for base, dirs, files in os.walk(root, topdown=True, followlinks=False, onerror=lambda exc: result.errors.append(str(exc))):
                dirs[:] = [
                    name
                    for name in dirs
                    if name not in {"$RECYCLE.BIN", "System Volume Information"}
                    and not Path(base, name).is_symlink()
                ]
                for name in files:
                    key = name.casefold()
                    if key in targets:
                        candidates.setdefault(key, []).append(Path(base, name))
        except OSError as exc:
            result.errors.append(str(exc))
    for track in missing:
        if should_cancel is not None and should_cancel():
            break
        name_key = Path(track.path).name.casefold()
        choices: list[tuple[int, int, str, Path]] = []
        for candidate in candidates.get(name_key, []):
            key = _norm(candidate)
            if key in used_by_path or not candidate.is_file():
                continue
            duration = _duration_ms(candidate)
            if duration is None:
                continue
            difference = abs(duration - int(track.duration_ms))
            tolerance = max(250, min(2500, int(track.duration_ms) * 0.01))
            if difference <= tolerance:
                choices.append((difference, len(candidate.parts), str(candidate).casefold(), candidate))
        if not choices:
            # The same file can already belong to a newer row after the user
            # re-imported a renamed folder.  Merge the stale duplicate instead
            # of assigning one file to two library entries or leaving a ghost.
            used_choices: list[tuple[int, int, str, Path, Track]] = []
            for candidate in candidates.get(name_key, []):
                owner = used_by_path.get(_norm(candidate))
                if owner is None or owner.id == track.id or not candidate.is_file():
                    continue
                duration = _duration_ms(candidate)
                if duration is None:
                    continue
                difference = abs(duration - int(track.duration_ms))
                tolerance = max(250, min(2500, int(track.duration_ms) * 0.01))
                if difference <= tolerance:
                    used_choices.append(
                        (difference, len(candidate.parts), str(candidate).casefold(), candidate, owner)
                    )
            if used_choices:
                used_choices.sort(key=lambda item: (item[0], item[1], item[2]))
                owner = used_choices[0][4]
                try:
                    repository.merge_duplicate_track(track.id, owner.id)
                except Exception as exc:
                    result.errors.append(f"{track.title}：{exc}")
                    result.not_found.append(track.id)
                    continue
                result.merged.append(
                    MergedTrack(track.id, owner.id, track.title, str(Path(owner.path).absolute()))
                )
                continue
            result.not_found.append(track.id)
            continue
        choices.sort(key=lambda item: (item[0], item[1], item[2]))
        chosen = choices[0][3]
        old_path = track.path
        try:
            repository.update_track_path(track.id, chosen)
        except Exception as exc:
            result.errors.append(f"{track.title}：{exc}")
            result.not_found.append(track.id)
            continue
        used_by_path[_norm(chosen)] = track
        track.path = str(chosen.absolute())
        result.relocated.append(
            RelocatedTrack(track.id, track.title, old_path, track.path)
        )
    return result


__all__ = ["MergedTrack", "RelocatedTrack", "RelocationResult", "relocate_missing_tracks"]
