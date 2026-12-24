from __future__ import annotations

import shutil
from pathlib import Path

from merodita.db import Repository
from merodita.paths import AppPaths, migrate_legacy_data, stable_data_root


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
    monkeypatch.setattr("merodita.paths.legacy_data_roots", lambda: [legacy])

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


def test_sonnet_era_database_and_backups_are_imported(tmp_path: Path, monkeypatch) -> None:
    legacy = tmp_path / "SonnetCloudAudition"
    legacy_paths = AppPaths(legacy)
    legacy_paths.ensure()
    (legacy_paths.curves_dir / "old.csv").write_text("20,80\n1000,85\n", encoding="utf-8")
    repository = Repository(legacy_paths.db_path)
    repository.add_headphone(
        "Old Headphone",
        legacy_paths.curves_dir / "old.csv",
        point_count=2,
        f_min=20.0,
        f_max=20000.0,
    )
    repository.close()
    # Simulate the pre-rename filename and backup naming.
    old_db = legacy / "sonnet.db"
    legacy_paths.db_path.rename(old_db)
    (legacy / "backups").mkdir(exist_ok=True)
    shutil.copy2(old_db, legacy / "backups" / "sonnet-old.db")

    target_paths = AppPaths(tmp_path / "Merodita")
    target_paths.ensure()
    monkeypatch.setattr("merodita.paths.legacy_data_roots", lambda: [legacy])

    assert migrate_legacy_data(target_paths) == legacy
    assert target_paths.db_path.exists()
    assert not (target_paths.root / "sonnet.db").exists()
    renamed_backup = target_paths.backups_dir / "merodita-old.db"
    assert renamed_backup.exists()
    assert not (target_paths.backups_dir / "sonnet-old.db").exists()
    reopened = Repository(target_paths.db_path)
    headphone = reopened.list_headphones()[0]
    assert Path(headphone.curve_path).parent == target_paths.curves_dir
    reopened.close()
    backup_connection = Repository(renamed_backup)
    backup_headphone = backup_connection.list_headphones()[0]
    assert Path(backup_headphone.curve_path).parent == target_paths.curves_dir
    backup_connection.close()
