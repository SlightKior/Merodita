from __future__ import annotations

from pathlib import Path

from sonnet.db import Repository
from sonnet.paths import AppPaths, migrate_legacy_data, stable_data_root


def test_project_data_root_is_stable() -> None:
    project_root = Path(__file__).resolve().parents[1]
    assert stable_data_root() == project_root / "data"


def test_legacy_data_migration(tmp_path: Path, monkeypatch) -> None:
    legacy = tmp_path / "legacy"
    legacy_paths = AppPaths(legacy)
    legacy_paths.ensure()
    (legacy_paths.curves_dir / "curve.csv").write_text("1000,0\n", encoding="utf-8")
    (legacy_paths.photos_dir / "photo.png").write_bytes(b"png")
    (legacy_paths.covers_dir / "cover.jpg").write_bytes(b"jpg")
    (legacy_paths.root / "settings.ini").write_text("[ui]\nsidebar_visible=true\n", encoding="utf-8")

    repository = Repository(legacy_paths.db_path)
    repository.add_headphone(
        "Old Headphone",
        legacy_paths.curves_dir / "curve.csv",
        point_count=2,
        f_min=20.0,
        f_max=20000.0,
    )
    repository.add_photo(
        legacy_paths.photos_dir / "photo.png",
        "Old Photo",
        10,
        10,
        False,
        "photo-sha",
    )
    repository.add_cover(
        legacy_paths.covers_dir / "cover.jpg",
        "Old Cover",
        10,
        10,
        "cover-sha",
    )
    repository.close()

    target_paths = AppPaths(tmp_path / "new")
    target_paths.ensure()
    monkeypatch.setattr("sonnet.paths.legacy_data_roots", lambda: [legacy])

    migrated = migrate_legacy_data(target_paths)
    assert migrated == legacy
    assert (target_paths.curves_dir / "curve.csv").exists()
    assert (target_paths.photos_dir / "photo.png").exists()
    assert (target_paths.settings_path).exists()

    migrated_repo = Repository(target_paths.db_path)
    headphone = migrated_repo.list_headphones()[0]
    photo = migrated_repo.list_photos()[0]
    cover = migrated_repo.list_covers()[0]
    assert Path(headphone.curve_path).parent == target_paths.curves_dir
    assert Path(photo.path).parent == target_paths.photos_dir
    assert Path(cover.path).parent == target_paths.covers_dir
    migrated_repo.close()
