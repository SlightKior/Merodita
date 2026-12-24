from __future__ import annotations

from merodita.ui.shortcuts import (
    SHORTCUT_ACTIONS,
    default_bindings,
    load_shortcut_bindings,
    normalize_sequence,
    pretty_sequence,
    save_shortcut_bindings,
)


def test_shortcut_defaults_match_the_approved_plan() -> None:
    assert len(SHORTCUT_ACTIONS) == 28
    bindings = default_bindings()
    assert bindings["ab_toggle"] == ["Enter", "Q"]
    assert bindings["split"] == ["K"]
    assert bindings["undo_timeline"] == ["Ctrl+Z"]
    assert bindings["redo_timeline"] == ["Ctrl+Y"]
    assert bindings["play_selected"] == ["Ctrl+Enter"]
    assert bindings["shortcut_help"] == ["F1"]


def test_shortcut_sequences_are_normalized_for_display() -> None:
    assert normalize_sequence("Return") == "Enter"
    assert normalize_sequence("Ctrl+Return") == "Ctrl+Enter"
    assert pretty_sequence("Delete") == "Delete"
    assert pretty_sequence("PgUp") == "PageUp"
    assert pretty_sequence("PgDown") == "PageDown"


def test_shortcut_bindings_round_trip(tmp_path) -> None:
    settings_path = tmp_path / "settings.ini"
    bindings = default_bindings()
    bindings["split"] = []
    bindings["ab_toggle"] = ["Q", "Return"]
    save_shortcut_bindings(settings_path, bindings)

    loaded = load_shortcut_bindings(settings_path)
    assert loaded["split"] == []
    assert loaded["ab_toggle"] == ["Q", "Enter"]
    assert loaded["undo_timeline"] == ["Ctrl+Z"]
