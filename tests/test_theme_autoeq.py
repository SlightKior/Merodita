from __future__ import annotations

from PySide6.QtCore import QSettings

from merodita.autoeq import AutoEQService
from merodita.paths import AppPaths
from merodita.ui.input_guard import SETTINGS_KEY, load_wheel_setting
from merodita.ui.theme import (
    DEFAULT_FONT_FAMILY,
    DEFAULT_THEME,
    THEME_OPTIONS,
    _theme_palette,
    build_style_sheet,
    load_ui_theme,
)


def test_font_style_sheet_is_configurable() -> None:
    default = build_style_sheet(DEFAULT_FONT_FAMILY, 13)
    assert 'font-family: "Microsoft YaHei UI";' in default

    larger = build_style_sheet("Microsoft YaHei", 16)
    assert 'font-family: "Microsoft YaHei";' in larger
    assert "font-size: 16px;" in larger
    assert "font-size: 21px;" in larger  # 17px * 16 / 13


def test_theme_presets_are_complete() -> None:
    assert len(THEME_OPTIONS) >= 9
    roles = (
        "ink",
        "topbar",
        "sidebar",
        "sidebar_alt",
        "border_light",
        "accent",
        "text",
        "text_muted",
        "text_dark",
        "light_accent",
    )
    for key, _label in THEME_OPTIONS:
        palette = _theme_palette(key)
        assert all(palette[role] for role in roles)
        sheet = build_style_sheet(DEFAULT_FONT_FAMILY, 13, key)
        assert palette["ink"] in sheet
        assert palette["accent"] in sheet


def test_theme_setting_loads_and_validates(tmp_path) -> None:
    settings_path = tmp_path / "settings.ini"
    assert load_ui_theme(settings_path) == DEFAULT_THEME
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    settings.setValue("ui/theme", "red")
    settings.sync()
    assert load_ui_theme(settings_path) == "red"
    settings.setValue("ui/theme", "not-a-theme")
    settings.sync()
    assert load_ui_theme(settings_path) == DEFAULT_THEME


def test_wheel_setting_is_off_by_default(tmp_path) -> None:
    settings_path = tmp_path / "settings.ini"
    assert load_wheel_setting(settings_path) is False
    settings = QSettings(str(settings_path), QSettings.IniFormat)
    settings.setValue(SETTINGS_KEY, True)
    settings.sync()
    assert load_wheel_setting(settings_path) is True


def test_autoeq_local_catalog_is_over_ear_only(tmp_path) -> None:
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    service = AutoEQService(paths)
    local = service.local_entries()
    assert len(local) >= 100
    assert all(entry.category == "over-ear" for entry in local)
    assert len(service.search("", "Sony")) > 0
    assert len(service.search("", "Moondrop")) > 0
    assert service.info.missing_brands == ["Tanchjim"]
    assert any(
        entry.model == "Sony WH-1000XM5"
        for entry in service.search("WH-1000XM5", include_all=True)
    )
