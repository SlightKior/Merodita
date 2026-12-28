from __future__ import annotations

from PySide6.QtCore import QSettings

from merodita.autoeq import AutoEQService
from merodita.paths import AppPaths
from merodita.ui.input_guard import SETTINGS_KEY, load_wheel_setting
from merodita.ui.theme import (
    DEFAULT_FONT_FAMILY,
    DEFAULT_STYLE,
    DEFAULT_THEME,
    THEME_OPTIONS,
    _theme_palette,
    build_style_sheet,
    load_ui_style,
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


def test_mist_themes_persist_and_preserve_classic_preferences(tmp_path) -> None:
    path = tmp_path / "mist.ini"
    assert load_ui_theme(path) == "mist_blue"
    assert "#PlayerSurface" in build_style_sheet(DEFAULT_FONT_FAMILY, 13, "blue")
    assert "#PlayerSurface" not in build_style_sheet(DEFAULT_FONT_FAMILY, 13, "blue", "classic")
    settings = QSettings(str(path), QSettings.IniFormat)
    settings.setValue("ui/font_size", 14)
    settings.sync()
    assert load_ui_theme(path) == "blue"
    for name in ("mist_blue", "mist_rose", "mist_navy", "mist_violet"):
        settings.setValue("ui/theme", name)
        settings.sync()
        assert load_ui_theme(path) == name
        sheet = build_style_sheet(DEFAULT_FONT_FAMILY, 16, name)
        assert "#PlayerSurface" in sheet and "@" not in sheet
        assert _theme_palette(name)["mist"] == name


def test_style_and_theme_are_independent(tmp_path) -> None:
    path = tmp_path / "style.ini"
    assert load_ui_style(path) == DEFAULT_STYLE == "modern"
    settings = QSettings(str(path), QSettings.IniFormat)
    settings.setValue("ui/style", "classic")
    settings.sync()
    assert load_ui_style(path) == "classic"
    assert load_ui_theme(path) == "mist_blue"
    settings.setValue("ui/theme", "purple")
    settings.setValue("ui/style", "invalid")
    settings.sync()
    assert load_ui_style(path) == "modern"
    assert load_ui_theme(path) == "purple"


def test_all_colors_support_both_layouts() -> None:
    from merodita.ui.theme import STYLE_SHEET

    assert len(THEME_OPTIONS) == 13
    for name, _ in THEME_OPTIONS:
        modern = build_style_sheet(DEFAULT_FONT_FAMILY, 13, name)
        classic = build_style_sheet(DEFAULT_FONT_FAMILY, 13, name, style="classic")
        assert "#PlayerSurface" in modern and "#PlayerSurface" not in classic
        assert "@" not in modern + classic
        assert _theme_palette(name)["mist"] == name
        assert not _theme_palette(name, "classic").get("mist")
        if name not in {"mist_blue", "mist_rose"}:
            palette = _theme_palette(name, "classic")
            fields = classic.rsplit("QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QKeySequenceEdit {", 1)[1]
            assert f"background: {palette['topbar']}; color: {palette['text']};" in fields.split("}", 1)[0]
    assert build_style_sheet(DEFAULT_FONT_FAMILY, 13, "blue", "classic").startswith(STYLE_SHEET)


def test_mist_text_contrast() -> None:
    from PySide6.QtGui import QColor

    def luminance(color):
        rgb = QColor(color).getRgbF()[:3]
        return sum(w * (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4)
                   for c, w in zip(rgb, (.2126, .7152, .0722)))

    for name, _ in THEME_OPTIONS:
        palette = _theme_palette(name)
        pairs = [(ink, stop) for ink in ("text", "text_muted", "accent", "wave")
                 for stop in ("topbar", "sidebar_alt", "border_light")]
        for fg, bg in pairs + [("accent_text", "accent"), ("effect_text", "effect_on")]:
            low, high = sorted((luminance(palette[fg]), luminance(palette[bg])))
            assert (high + .05) / (low + .05) >= 4.5, (name, fg, bg)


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
