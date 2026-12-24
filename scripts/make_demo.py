"""生成一组只用于界面验收的演示素材。

运行：
    .\\.venv\\Scripts\\python.exe scripts\\make_demo.py .testdata\\demo
"""

from __future__ import annotations

import math
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from mutagen.flac import FLAC, Picture
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from merodita.db import Repository
from merodita.library import LibraryService
from merodita.models import SegmentDraft
from merodita.paths import AppPaths


FIXTURES = ROOT / "tests" / "fixtures"
AUTOEQ_CURVES = ROOT / "merodita" / "assets" / "autoeq" / "curves"


def _asset(name: str) -> Path:
    return FIXTURES / name


def make_demo_art(target: Path) -> tuple[Path, Path, Path]:
    """Generate original demo artwork so the public demo needs no stock images."""
    art_dir = target / "demo_art"
    art_dir.mkdir(parents=True, exist_ok=True)
    size = 640
    yy, xx = np.mgrid[0:size, 0:size]
    pixels = np.zeros((size, size, 3), dtype=np.uint8)
    pixels[..., 0] = np.clip(22 + 110 * xx / size, 0, 255).astype(np.uint8)
    pixels[..., 1] = np.clip(52 + 78 * yy / size, 0, 255).astype(np.uint8)
    pixels[..., 2] = np.clip(100 + 110 * (1 - xx / size), 0, 255).astype(np.uint8)
    cover = Image.fromarray(pixels, "RGB")
    draw = ImageDraw.Draw(cover)
    draw.ellipse((170, 110, 470, 410), outline=(197, 220, 244), width=10)
    draw.ellipse((220, 160, 420, 360), outline=(124, 164, 204), width=5)
    draw.ellipse((295, 235, 345, 285), fill=(197, 220, 244))
    draw.text((size // 2, 472), "MERODITA", font=ImageFont.load_default(size=92), fill=(238, 247, 255), anchor="mm")
    draw.text((size // 2, 550), "DEMO SESSION", font=ImageFont.load_default(size=26), fill=(184, 211, 237), anchor="mm")
    cover_path = art_dir / "demo_cover.jpg"
    cover.save(cover_path, quality=92)

    def headphone(path: Path, accent: tuple[int, int, int], shell: tuple[int, int, int]) -> None:
        image = Image.new("RGBA", (720, 720), (0, 0, 0, 0))
        painter = ImageDraw.Draw(image)
        painter.arc((178, 74, 542, 594), start=198, end=342, fill=accent + (255,), width=48)
        painter.line((190, 356, 154, 436), fill=accent + (255,), width=20)
        painter.line((530, 356, 566, 436), fill=accent + (255,), width=20)
        for box in ((96, 392, 286, 652), (434, 392, 624, 652)):
            painter.rounded_rectangle(box, radius=78, fill=shell + (255,), outline=accent + (255,), width=12)
            cx = (box[0] + box[2]) // 2
            painter.ellipse((cx - 58, 454, cx + 58, 590), fill=(20, 42, 62, 255), outline=accent + (230,), width=8)
            painter.ellipse((cx - 26, 496, cx + 26, 548), fill=accent + (255,))
        painter.rounded_rectangle((304, 310, 416, 430), radius=32, fill=shell + (255,), outline=accent + (255,), width=10)
        image.save(path, "WEBP", quality=92)

    source_path = art_dir / "demo_headphones_blue.webp"
    target_path = art_dir / "demo_headphones_teal.webp"
    headphone(source_path, (147, 188, 230), (37, 72, 104))
    headphone(target_path, (119, 191, 179), (29, 65, 66))
    return cover_path, source_path, target_path


def make_music(path: Path, seconds: float, seed: int, root: float) -> None:
    sample_rate = 48000
    frames = int(sample_rate * seconds)
    time_axis = np.arange(frames, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(seed)
    progression = [
        (0.0, 3.5, [1.0, 1.25, 1.5, 2.0]),
        (0.0, 3.5, [0.89, 1.12, 1.34, 1.78]),
        (0.0, 3.5, [0.75, 1.0, 1.25, 1.5]),
        (0.0, 3.5, [0.67, 0.9, 1.12, 1.34]),
    ]
    left = np.zeros(frames, dtype=np.float64)
    right = np.zeros(frames, dtype=np.float64)
    segment = int(sample_rate * 4.0)
    for index, start in enumerate(range(0, frames, segment)):
        end = min(frames, start + segment)
        local = np.arange(end - start, dtype=np.float64) / sample_rate
        chord = progression[index % len(progression)][2]
        env = np.minimum(1.0, local / 0.18) * np.exp(-local * 0.08)
        env[-min(len(env), 1200) :] *= np.linspace(1.0, 0.0, min(len(env), 1200))
        for note_index, ratio in enumerate(chord):
            frequency = root * ratio
            phase = rng.uniform(0, 2 * math.pi)
            vibrato = 1.0 + 0.0018 * np.sin(2 * math.pi * 4.2 * local + note_index)
            wave = (
                0.5 * np.sin(2 * math.pi * frequency * local * vibrato + phase)
                + 0.18 * np.sin(2 * math.pi * frequency * 2.0 * local + phase * 0.7)
                + 0.06 * np.sin(2 * math.pi * frequency * 3.0 * local + phase * 0.3)
            )
            pan = (note_index + 1) / (len(chord) + 1)
            left[start:end] += wave * env
            right[start:end] += wave * env * 0.86
            if note_index % 2 == 0:
                left[start:end] += wave * env * (1.0 - pan) * 0.15
            else:
                right[start:end] += wave * env * pan * 0.2
    bass = 0.35 * np.sin(2 * math.pi * root * 0.5 * time_axis) * (0.5 + 0.5 * np.sin(2 * math.pi * 0.125 * time_axis))
    left += bass
    right += bass
    master = np.stack([left, right], axis=1)
    master *= 0.9 / max(1e-9, float(np.max(np.abs(master))))
    fade = int(sample_rate * 0.12)
    master[:fade] *= np.linspace(0.0, 1.0, fade)[:, None]
    master[-fade:] *= np.linspace(1.0, 0.0, fade)[:, None]
    sf.write(str(path), master.astype(np.float32), sample_rate, subtype="PCM_24")


def embed_cover_and_tags(path: Path, title: str, artist: str, album: str, cover_path: Path) -> None:
    audio = FLAC(str(path))
    audio["title"] = title
    audio["artist"] = artist
    audio["album"] = album
    with Image.open(cover_path) as image:
        width, height = image.size
    picture = Picture()
    picture.type = 3
    picture.mime = "image/jpeg"
    picture.width = width
    picture.height = height
    picture.depth = 24
    picture.data = cover_path.read_bytes()
    audio.add_picture(picture)
    audio.save()


def main() -> int:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else ".testdata/demo").resolve()
    if target.exists():
        shutil.rmtree(target)
    paths = AppPaths(target)
    paths.ensure()
    repository = Repository(paths.db_path)
    library = LibraryService(repository, paths)

    source_headphone = library.import_curve(
        AUTOEQ_CURVES / "f0e7749a15ff0177.csv",
        name="Sennheiser HD 660S2",
        measurement_source="oratory1990",
    )
    target_headphone = library.import_curve(
        AUTOEQ_CURVES / "2bc13a048dab99bd.csv",
        name="Sennheiser HD 490 Pro",
        measurement_source="oratory1990",
        notes="mixing earpads",
    )

    cover_path, source_default_photo, target_default_photo = make_demo_art(target)
    source_photo_path = Path(
        os.environ.get("MERODITA_DEMO_SOURCE_PHOTO") or source_default_photo
    )
    target_photo_path = Path(
        os.environ.get("MERODITA_DEMO_TARGET_PHOTO") or target_default_photo
    )
    source_photo = library.import_photo(source_photo_path)
    target_photo = library.import_photo(target_photo_path)
    repository.assign_photo(source_headphone.id, source_photo.id)
    repository.assign_photo(target_headphone.id, target_photo.id)

    audio_dir = target / "demo_tracks"
    audio_dir.mkdir(parents=True, exist_ok=True)
    track_specs = [
        ("Merodita", "Merodita Lab", "Demo Session", 36.0, 440.0, 7),
        ("Afterglow", "Merodita Lab", "Demo Session", 28.0, 392.0, 11),
    ]
    track_ids: list[int] = []
    for title, artist, album, seconds, root, seed in track_specs:
        audio_path = audio_dir / f"{title}.flac"
        make_music(audio_path, seconds, seed, root)
        embed_cover_and_tags(audio_path, title, artist, album, cover_path)
        track = library.import_track(audio_path)
        track_ids.append(track.id)

    first = repository.get_track(track_ids[0])
    second = repository.get_track(track_ids[1])
    assert first is not None and second is not None
    scene = repository.ensure_scene(first.id, first.duration_ms)
    repository.save_scene(
        scene.id,
        first.id,
        source_headphone.id,
        crossfade_ms=30,
        segments=[
            SegmentDraft(0, 9000, target_headphone.id),
            SegmentDraft(9000, 18000, None),
            SegmentDraft(18000, first.duration_ms, target_headphone.id),
        ],
        duration_ms=first.duration_ms,
    )
    second_scene = repository.ensure_scene(second.id, second.duration_ms)
    repository.save_scene(
        second_scene.id,
        second.id,
        source_headphone.id,
        crossfade_ms=30,
        segments=[SegmentDraft(0, second.duration_ms, target_headphone.id)],
        duration_ms=second.duration_ms,
    )

    print(f"数据库：{paths.db_path}")
    print(f"耳机：{source_headphone.name} 到 {target_headphone.name}")
    print(f"曲目：{len(track_ids)} 首")
    print(f"第一首：{first.title} {first.duration_ms} ms")
    repository.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
