from __future__ import annotations

import json
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pytest
import soundfile as sf

from merodita.ambient import (
    ARCHIVE_KIND,
    MAX_LAYERS,
    AmbientError,
    AmbientLayer,
    AmbientMix,
    AmbientNameConflict,
    AmbientStore,
)
from merodita.ambient_audio import AmbientAudioEngine, ui_gain
from merodita.player import PlaybackEngine


@pytest.fixture
def store(tmp_path):
    return AmbientStore(tmp_path / "profile")


def _write_tone(path: Path, frequency: float = 220.0, duration: float = 1.0,
                amplitude: float = 0.2, rate: int = 48000, channels: int = 1) -> Path:
    t = np.arange(int(duration * rate), dtype=np.float32) / rate
    wave = amplitude * np.sin(2 * np.pi * frequency * t)
    data = wave if channels == 1 else np.column_stack([wave, wave * 0.7])
    sf.write(path, data.astype(np.float32), rate, subtype="PCM_16")
    return path


def _wait(engine: AmbientAudioEngine, timeout: float = 5.0) -> None:
    assert engine.wait_ready(timeout), engine.snapshot()


def _render(engine: AmbientAudioEngine, blocks: int, *, playing: bool = True,
            frames: int = 1024) -> list[np.ndarray]:
    result = []
    for _ in range(blocks):
        out = np.zeros((frames, 2), dtype=np.float32)
        engine.render(out, music_playing=playing)
        result.append(out)
    return result


def test_catalog_matches_ambitus_contract(store):
    catalog = store.catalog
    assert len(catalog.sources) == 31
    assert len(catalog.categories) == 9
    assert len(catalog.presets) == 36
    assert {source.kind for source in catalog.sources} == {"loop", "event", "noise"}
    assert sum(source.kind == "noise" for source in catalog.sources) == 3
    assert sum(source.kind == "event" for source in catalog.sources) == 9
    assert {preset.art for preset in catalog.presets} == set(range(9))
    for art in range(9):
        assert len([preset for preset in catalog.presets if preset.art == art]) == 4
    assert all(len(preset.layers) <= MAX_LAYERS for preset in catalog.presets)
    assert store.missing_builtin_ids() == []
    assert store.enabled is False
    assert store.follow_music is True
    assert store.effective.id == "amb_101"
    assert store.effective.name == "雨落窗前"


def test_apply_saves_only_explicit_values_and_restores(tmp_path):
    root = tmp_path / "profile"
    store = AmbientStore(root)
    draft = store.effective.clone()
    draft.name = "雨夜测试"
    draft.master = 37
    draft.layers[0].level = 61
    draft.layers[0].pan = -23
    assert store.enabled is False and store.effective.master == 18
    stored = store.apply(draft, enabled=True, follow_music=False, timer_minutes=45)
    assert stored.master == 37 and stored.layers[0].level == 61
    assert store.enabled is True and store.follow_music is False and store.timer_minutes == 45
    raw = json.loads((root / "ambient.json").read_text(encoding="utf-8"))
    assert raw["schema"] == 1 and raw["effective"]["master"] == 37
    # Unapplied drafts and preview state are never part of the store.
    draft.master = 99
    assert AmbientStore(root).effective.master == 37
    reopened = AmbientStore(root)
    assert reopened.enabled is True and reopened.follow_music is False
    assert reopened.timer_minutes == 45 and reopened.effective.name == "雨夜测试"
    assert reopened.effective.layers[0].pan == -23


def test_favorites_user_mix_management_and_conflicts(store):
    assert store.toggle_favorite("amb_101") is True
    assert store.toggle_favorite("amb_101") is False
    assert store.toggle_favorite("amb_202") is True
    draft = store.effective.clone()
    draft.name = "回家路上"
    saved = store.save_user_mix(draft, "回家路上")
    assert saved.id.startswith("mix-") and saved.id in store.user_mixes
    assert "回家路上" in [mix.name for mix in store.user_mixes.values()]
    with pytest.raises(AmbientNameConflict):
        store.save_user_mix(draft, "雨落窗前")
    other = store.save_user_mix(draft, "另一套")
    with pytest.raises(AmbientNameConflict):
        store.rename_user_mix(other.id, "回家路上")
    renamed = store.rename_user_mix(other.id, "归家")
    assert renamed.name == "归家" and renamed.id == other.id
    duplicate = store.duplicate_user_mix(saved.id)
    assert duplicate.id != saved.id and duplicate.name == "回家路上 副本"
    assert all(a.uid != b.uid for a, b in zip(saved.layers, duplicate.layers))
    store.toggle_favorite(saved.id)
    assert store.delete_user_mix(saved.id) is True
    assert saved.id not in store.favorites and saved.id not in store.user_mixes
    # A saved name may be explicitly reclaimed through overwrite.
    replacement = store.save_user_mix(renamed, "归家", overwrite_id=other.id)
    assert replacement.id == other.id


def test_import_dedup_validation_and_export_roundtrip(tmp_path, store):
    source = _write_tone(tmp_path / "窗外雨声.wav", duration=1.2, channels=2)
    first = store.import_recording(source)
    assert first.id.startswith("imp-") and first.name == "窗外雨声"
    original_path = store.recording_file(first.id)
    assert original_path is not None and original_path.is_file()
    original_hash = store.imports[first.id]["sha256"]
    second = store.import_recording(source)
    assert second.id == first.id
    assert len(store.imports) == 1
    assert len(list((tmp_path / "profile" / "ambient" / "imports").glob("*.wav"))) == 1
    corrupt = tmp_path / "损坏.ogg"
    corrupt.write_bytes(b"not an ogg")
    with pytest.raises(AmbientError):
        store.import_recording(corrupt)
    wrong_suffix = tmp_path / "x.mp3"
    wrong_suffix.write_bytes(b"not supported here")
    with pytest.raises(AmbientError):
        store.import_recording(wrong_suffix)
    draft = store.effective.clone()
    draft.name = "回家路上"
    draft.art = 5
    draft.layers = [
        AmbientLayer("train", level=40, interval_min_s=None),
        AmbientLayer("crackle", level=20, interval_min_s=4, interval_max_s=10),
        AmbientLayer(first.id, level=55, pan=-20, mode="loop"),
    ]
    saved = store.save_user_mix(draft, "回家路上")
    archive_path = tmp_path / "回家路上.merodita-ambient.zip"
    store.export_mix(saved.id, archive_path)
    with ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["kind"] == ARCHIVE_KIND and manifest["version"] == 1
        assert manifest["recordings"][0]["entry"].endswith(".wav")
        assert manifest["mixes"][0]["layers"][0]["source"] == "train"
        assert manifest["mixes"][0]["layers"][1]["interval_min_s"] == 4
        embedded = archive.read(manifest["recordings"][0]["entry"])
        assert len(embedded) == original_path.stat().st_size
        assert hash_bytes(embedded) == original_hash
    other_root = tmp_path / "other"
    other = AmbientStore(other_root)
    imported = other.import_mix_archive(archive_path)
    assert len(imported) == 1 and imported[0].name == "回家路上"
    assert imported[0].layers[0].source == "train"
    assert imported[0].layers[2].source == first.id
    assert other.recording_file(first.id) is not None
    assert other.recording_file(first.id).stat().st_size == original_path.stat().st_size
    # Re-importing with renamed conflict never aliases the saved recipe.
    again = other.import_mix_archive(archive_path)
    assert again[0].id != imported[0].id and again[0].name != imported[0].name
    overwritten = other.import_mix_archive(archive_path, conflict="overwrite")
    assert overwritten[0].id == imported[0].id
    assert len(other.user_mixes) == 2
    with pytest.raises(AmbientNameConflict):
        other.import_mix_archive(archive_path, conflict="reject")


def hash_bytes(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def test_archive_rejects_traversal_duplicate_and_unknown_version(tmp_path, store):
    saved = store.save_user_mix(store.effective.clone(), "安全测试")
    good = tmp_path / "good.zip"
    store.export_mix(saved.id, good)
    with ZipFile(good) as source:
        files = {name: source.read(name) for name in source.namelist()}
    bad = tmp_path / "traversal.zip"
    with ZipFile(bad, "w", ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("../escape.txt", b"no")
    before = set(store.user_mixes)
    with pytest.raises(AmbientError):
        store.import_mix_archive(bad)
    assert set(store.user_mixes) == before and not (tmp_path / "escape.txt").exists()
    for version in (0, 999, "1"):
        changed = dict(json.loads(files["manifest.json"]))
        changed["version"] = version
        bad = tmp_path / f"version-{version}.zip"
        with ZipFile(bad, "w", ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(changed))
        with pytest.raises(AmbientError):
            store.import_mix_archive(bad)
    bad = tmp_path / "duplicate.zip"
    with ZipFile(bad, "w", ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", files["manifest.json"])
        archive.writestr("manifest.json", files["manifest.json"])
    with pytest.raises(AmbientError):
        store.import_mix_archive(bad)


def test_ambient_off_is_bit_exact_against_previous_music_path(tmp_path):
    rng = np.random.default_rng(42)
    processed = rng.normal(0, 0.12, (12000, 2)).astype(np.float32)
    dry = rng.normal(0, 0.15, (12000, 2)).astype(np.float32)
    plain = PlaybackEngine()
    # A real idle ambient engine must also be inert.
    idle = AmbientAudioEngine(AmbientStore(tmp_path / "idle"))
    attached = PlaybackEngine(ambient=idle)
    for engine in (plain, attached):
        engine.set_buffers(processed, dry, 48000, None)
        engine.set_volume(0.73)
        engine._stream = _CapturingStream()
        engine._playing = True
    outs_plain, outs_attached = [], []
    for index in range(12):
        a = np.zeros((1024, 2), dtype=np.float32)
        b = np.zeros((1024, 2), dtype=np.float32)
        plain._callback(a, 1024, None, None)
        attached._callback(b, 1024, None, None)
        outs_plain.append(a.copy())
        outs_attached.append(b.copy())
        if index == 3:
            plain.set_original(True)
            attached.set_original(True)
        if index == 7:
            plain.set_original(False)
            attached.set_original(False)
    assert np.array_equal(np.concatenate(outs_plain), np.concatenate(outs_attached))
    idle.shutdown()


class _CapturingStream:
    active = True

    def __init__(self) -> None:
        self.stops = 0
        self.closes = 0

    def stop(self) -> None:
        self.stops += 1

    def close(self) -> None:
        self.closes += 1


def test_independent_no_song_fills_full_blocks_without_moving_music(store, tmp_path):
    recording = store.import_recording(_write_tone(tmp_path / "ambience.wav", duration=1.5), "环境测试")
    engine = AmbientAudioEngine(store)
    mix = AmbientMix("mix-x", "只有环境声", 0, 80, [AmbientLayer(recording.id, level=100, uid="layer-a")])
    engine.set_mix(mix, rate=48000, follow=False)
    _wait(engine)
    player = PlaybackEngine(ambient=engine)
    player.set_volume(0.8)
    blocks = []
    for _ in range(50):
        out = np.zeros((1024, 2), dtype=np.float32)
        player._callback(out, 1024, None, None)
        blocks.append(out)
    audio = np.concatenate(blocks)
    assert player.playing is False and player.finished is False
    assert player.position_frames == 0 and player.position_ms == 0
    assert np.max(np.abs(audio[-2048:])) > 0.01
    assert np.isfinite(audio).all() and np.max(np.abs(audio)) <= 1.0
    assert engine.snapshot()["underrun_blocks"] == 0
    engine.shutdown()


def test_shared_stream_survives_buffer_changes_while_ambient_requests_it(store, tmp_path):
    recording = store.import_recording(_write_tone(tmp_path / "tone.wav"), "tone")
    engine = AmbientAudioEngine(store)
    mix = AmbientMix("mix-x", "m", 0, 35, [AmbientLayer(recording.id, uid="layer-a")])
    player = PlaybackEngine(ambient=engine)
    player.set_device(None)
    player.set_buffers(np.zeros((4096, 2), np.float32), np.zeros((4096, 2), np.float32), 48000, None)
    stream = _CapturingStream()
    player._stream = stream
    engine.set_mix(mix, rate=48000, follow=True)
    assert engine.requesting
    player.clear()
    assert player._stream is stream and stream.stops == stream.closes == 0
    player.set_buffers(np.zeros((2048, 2), np.float32), np.zeros((2048, 2), np.float32), 48000, None)
    assert player._stream is stream and stream.stops == stream.closes == 0
    player.set_ambient(None, rate=48000)
    assert not engine.requesting
    player.clear()
    assert player._stream is None and stream.stops == 1 and stream.closes == 1
    engine.shutdown()


def test_follow_gate_fades_pause_freezes_cursor_and_resumes(store, tmp_path):
    recording = store.import_recording(_write_tone(tmp_path / "tone.wav", duration=2.0), "tone")
    engine = AmbientAudioEngine(store)
    mix = AmbientMix("mix-x", "m", 0, 50, [AmbientLayer(recording.id, level=100, uid="layer-a")])
    engine.set_mix(mix, rate=48000, follow=True)
    _wait(engine)
    running = _render(engine, 55)
    assert np.max(np.abs(running[-1])) > 0.02
    assert engine.snapshot()["gate"] == pytest.approx(1.0)
    pause = _render(engine, 15, playing=False)
    cursor = engine.snapshot()["frame_cursor"]
    assert np.max(np.abs(pause[-1])) == 0.0
    assert engine.snapshot()["active_voices"] == 1  # kept for seamless resume
    assert cursor < 55 * 1024 + 15 * 1024  # stopped advancing after fade-out
    frozen = _render(engine, 8, playing=False)
    assert np.max(np.abs(np.stack(frozen))) == 0.0
    assert engine.snapshot()["frame_cursor"] == cursor
    resumed = _render(engine, 30, playing=True)
    assert np.max(np.abs(resumed[-1])) > 0.02
    assert engine.snapshot()["frame_cursor"] > cursor
    # Turning the bus off fades to exact zero and releases the voices.
    engine.set_mix(None, rate=48000, follow=False)
    _wait(engine)
    off = _render(engine, 20)
    assert np.max(np.abs(off[-1])) == 0.0 and engine.snapshot()["active_voices"] == 0
    engine.shutdown()


def test_pan_mute_solo_and_headroom_are_applied_only_to_ambient(store, tmp_path):
    a = store.import_recording(_write_tone(tmp_path / "a.wav", 220, duration=1.5), "A")
    b = store.import_recording(_write_tone(tmp_path / "b.wav", 330, duration=1.5), "B")
    engine = AmbientAudioEngine(store)
    layer_a = AmbientLayer(a.id, level=100, pan=-100, uid="layer-a")
    layer_b = AmbientLayer(b.id, level=100, pan=100, uid="layer-b")
    mix = AmbientMix("mix-x", "m", 0, 100, [layer_a, layer_b])
    engine.set_mix(mix, rate=48000, follow=False)
    _wait(engine)
    _render(engine, 50)
    raw = _render(engine, 1)[0]
    left_peak, right_peak = float(np.max(np.abs(raw[:, 0]))), float(np.max(np.abs(raw[:, 1])))
    assert left_peak > 0.08 and right_peak > 0.08
    with np.errstate(divide="ignore", invalid="ignore"):
        energy_left = float(np.sqrt(np.mean(raw[:, 0] ** 2)))
        energy_right = float(np.sqrt(np.mean(raw[:, 1] ** 2)))
    assert abs(energy_left - energy_right) / max(energy_left, energy_right) < 0.08
    layer_a.pan = -100
    layer_b.pan = 100
    layer_a.muted = True
    layer_b.muted = True
    layer_b.muted = False
    layer_b.pan = 100
    engine.set_mix(mix, rate=48000, follow=False)
    _render(engine, 30)
    only_b = _render(engine, 2)
    right = float(np.max(np.abs(np.stack(only_b)[:, :, 1])))
    left = float(np.max(np.abs(np.stack(only_b)[:, :, 0])))
    assert right > 0.02 and left < right * 0.01
    # Solo isolates one layer and ignores the muted flag only for others.
    layer_a.muted = False
    layer_b.muted = False
    layer_a.pan = layer_b.pan = 0
    layer_a.solo = True
    engine.set_mix(mix, rate=48000, follow=False)
    _render(engine, 30)
    solo_a = _render(engine, 2)
    layer_a.solo = False
    layer_b.solo = True
    engine.set_mix(mix, rate=48000, follow=False)
    _render(engine, 30)
    solo_b = _render(engine, 2)
    layer_b.solo = False
    engine.set_mix(mix, rate=48000, follow=False)
    _render(engine, 30)
    both = _render(engine, 2)
    rms = lambda blocks: float(np.sqrt(np.mean(np.stack(blocks).astype(np.float64) ** 2)))
    # The two equal-amplitude tones have lower RMS when isolated than together.
    assert rms(solo_a) < rms(both) * 0.9 and rms(solo_b) < rms(both) * 0.9
    assert abs(rms(solo_a) - rms(solo_b)) < 0.008
    # Ambient is scaled to the music's free headroom; it never pushes a sum
    # above full scale and does not pre-attenuate the music.
    layer_a.solo = False
    layer_b.solo = False
    layer_a.muted = layer_b.muted = False
    engine.set_mix(mix, rate=48000, follow=False)
    _render(engine, 25)
    framed = np.zeros((1024, 2), dtype=np.float32)
    framed[:, 0] = 0.94
    framed[:, 1] = -0.88
    before = framed.copy()
    engine.render(framed, music_playing=True)
    assert np.max(np.abs(framed)) <= 1.0 + 1e-6
    assert np.count_nonzero(framed != before) > 0
    # The loud fixed music samples could only stay at or move away from the
    # rail; the positive rail cannot have gained any music gain.
    assert np.max(framed[:, 0]) >= 0.94 - 1e-5
    engine.shutdown()


def test_six_layers_full_level_finish_fast_and_do_not_clip(store, tmp_path):
    rec = store.import_recording(_write_tone(tmp_path / "six.wav", 251, duration=1.5), "six")
    engine = AmbientAudioEngine(store)
    layers = [AmbientLayer(rec.id, level=100, pan=(-100 + i * 40), uid=f"layer-{i}") for i in range(6)]
    mix = AmbientMix("mix-x", "满声层", 0, 100, layers)
    engine.set_mix(mix, rate=48000, follow=False)
    _wait(engine)
    blocks = _render(engine, 35)
    assert all(np.isfinite(block).all() for block in blocks)
    assert max(float(np.max(np.abs(block))) for block in blocks) <= 1.0
    assert engine.snapshot()["underrun_blocks"] == 0
    times = []
    out = np.zeros((1024, 2), dtype=np.float32)
    for _ in range(150):
        before = time.perf_counter()
        engine.render(out, music_playing=True)
        times.append((time.perf_counter() - before) * 1000)
    assert np.percentile(times, 99) < 42.666 * 0.5
    engine.shutdown()


def test_procedural_noises_are_cross_block_stateful_and_distinct(store):
    spectrum = {}
    for name in ("white", "pink", "brown"):
        engine = AmbientAudioEngine(store)
        mix = AmbientMix("mix-x", name, 8, 100, [AmbientLayer(name, level=100, uid="layer-" + name)])
        engine.set_mix(mix, rate=48000, follow=False)
        _wait(engine)
        blocks = _render(engine, 100)
        data = np.concatenate(blocks)[-32768:, 0].astype(np.float64)
        rms = float(np.sqrt(np.mean(data ** 2)))
        assert 0.035 < rms < 0.14  # calibrated near the packaged sources
        assert np.isfinite(data).all()
        power = np.abs(np.fft.rfft(data * np.hanning(len(data)))) ** 2
        frequencies = np.fft.rfftfreq(len(data), 1 / 48000)
        spectrum[name] = float(np.sum(frequencies * power) / np.sum(power))
        # Adjacent block boundaries should look like ordinary samples, not
        # a filter-state reset click.
        diffs = np.abs(np.diff(np.concatenate(blocks)[:, 0]))
        boundaries = diffs[1023::1024]
        assert float(np.max(boundaries)) < float(np.max(diffs)) + 1e-6
        assert engine.snapshot()["underrun_blocks"] == 0
        engine.shutdown()
    assert spectrum["white"] > spectrum["pink"] > spectrum["brown"]
    assert spectrum["white"] > 4000 and spectrum["brown"] < 600


def test_random_event_intervals_produce_gaps_and_clip_within_bounds(store, tmp_path):
    clip = _write_tone(tmp_path / "short.wav", 880, duration=0.16, amplitude=0.25)
    src = store.import_recording(clip, "短促事件")
    layer = AmbientLayer(src.id, level=100, mode="random", interval_min_s=1.0, interval_max_s=1.7, uid="layer-r")
    mix = AmbientMix("mix-x", "事件", 0, 100, [layer])
    engine = AmbientAudioEngine(store)
    engine.set_mix(mix, rate=48000, follow=False)
    _wait(engine)
    blocks = _render(engine, 170)  # 3.63 s
    peak = np.array([float(np.max(np.abs(block))) for block in blocks])
    active = peak > 1e-5
    assert active.sum() >= 3
    # Events must not smear into a permanent drone: find a silent gap after
    # the first burst and before a later burst.
    first = int(np.argmax(active))
    last = int(len(active) - 1 - np.argmax(active[::-1]))
    assert (~active[first:last]).any()
    assert float(np.max(peak)) <= 0.30 and float(np.max(peak)) > 0.10
    assert engine.snapshot()["underrun_blocks"] == 0
    engine.shutdown()


def test_all_presets_and_variants_decode_and_prepare(store):
    engine = AmbientAudioEngine(store)
    try:
        for preset in store.catalog.presets:
            engine.set_mix(preset, rate=48000)
            _wait(engine)
            snapshot = engine.snapshot()
            assert snapshot["missing"] == [], preset.id
            blocks = _render(engine, 32)
            audio = np.stack(blocks)
            assert np.isfinite(audio).all()
            assert float(np.max(np.abs(audio))) > 1e-5, preset.id
            assert float(np.max(np.abs(audio))) <= 1.0
        for source in store.catalog.sources:
            if source.is_event:
                assert len(store.event_files(source.id)) == source.variants == 3
                for file in store.event_files(source.id):
                    data, rate = sf.read(file, dtype="float32")
                    assert rate == 48000 and data.ndim == 1 and len(data) > 1000
                    assert np.isfinite(data).all() and float(np.max(np.abs(data))) > 0.005
    finally:
        engine.shutdown()


def test_gain_mapping_hits_endpoints_and_is_monotonic():
    assert ui_gain(0) == 0.0 and ui_gain(100) == 1.0
    values = [ui_gain(v) for v in (10, 25, 50, 75, 100)]
    assert values == sorted(values) and len(set(values)) == len(values)
    assert ui_gain(25) == pytest.approx(0.125)


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
def test_device_rates_prepare_real_multilayer_recipe(store, rate):
    preset = store.builtin_mixes["amb_604"]  # train + wave + wind
    engine = AmbientAudioEngine(store)
    try:
        engine.set_mix(preset, rate=rate, follow=False)
        _wait(engine, 10.0)
        snapshot = engine.snapshot()
        assert snapshot["missing"] == [] and engine.sample_rate == rate
        blocks = _render(engine, 55)
        audio = np.stack(blocks)
        assert np.isfinite(audio).all()
        assert float(np.max(np.abs(audio))) > 0.003
        assert float(np.max(np.abs(audio[-1]))) <= 1.0
        assert snapshot["underrun_blocks"] == 0
    finally:
        engine.shutdown()


def test_missing_layer_is_isolated_and_relink_restores_it(store, tmp_path):
    original = store.import_recording(_write_tone(tmp_path / "旧的窗外雨声.wav", frequency=440, duration=1.2), "窗外雨声")
    missing_layer = AmbientLayer(original.id, level=100, uid="layer-missing")
    # Built-ins still decode while a user recording is gone.
    built_layer = AmbientLayer("rain", level=100, uid="layer-rain")
    mix = AmbientMix("mix-x", "有缺失", 0, 100, [built_layer, missing_layer])
    stored = store.recording_file(original.id)
    assert stored is not None
    stored.unlink()
    engine = AmbientAudioEngine(store)
    try:
        engine.set_mix(mix, rate=48000, follow=False)
        _wait(engine)
        assert engine.snapshot()["missing"] == [original.id]
        blocks = _render(engine, 50)
        assert float(np.max(np.abs(blocks[-1]))) > 0.005  # rain continues
        replacement = _write_tone(tmp_path / "新的窗外雨声.wav", frequency=660, duration=1.0)
        relinked = store.relink_recording(missing_layer, replacement)
        assert relinked.source != original.id and relinked.source.startswith("imp-")
        # The original import record is not deleted by relinking; both names remain.
        assert original.id in store.imports and relinked.source in store.imports
        engine.set_mix(mix, rate=48000, follow=False)
        _wait(engine)
        assert engine.snapshot()["missing"] == []
        engine._installed_revision = -1
        blocks = _render(engine, 45)
        assert float(np.max(np.abs(blocks[-1]))) > 0.005
    finally:
        engine.shutdown()


def test_song_tail_and_long_replacement_do_not_stop_independent_ambience(store, tmp_path):
    rec = store.import_recording(_write_tone(tmp_path / "bed.wav", 220, duration=2.0), "bed")
    ambient = AmbientAudioEngine(store)
    mix = AmbientMix("mix-x", "m", 0, 95, [AmbientLayer(rec.id, level=100, uid="layer-a")])
    ambient.set_mix(mix, rate=48000, follow=False)
    _wait(ambient)
    player = PlaybackEngine(ambient=ambient)
    player.set_volume(1.0)
    processed = np.full((5000, 2), 0.05, dtype=np.float32)
    dry = np.full((5000, 2), 0.08, dtype=np.float32)
    player.set_buffers(processed, dry, 48000, None)
    player.play = lambda: None  # keep this callback-only test away from hardware
    player._playing = True
    blocks = []
    for _ in range(6):
        out = np.zeros((1024, 2), dtype=np.float32)
        player._callback(out, 1024, None, None)
        blocks.append(out)
    # The music's non-integral tail ends inside block five; the ambient bus is
    # still present in the zero-filled remainder and continues afterwards.
    assert player.finished and not player.playing and player.position_frames == 5000
    assert np.max(np.abs(blocks[4][904:])) > 0.002
    tail = np.zeros((1024, 2), dtype=np.float32)
    player._callback(tail, 1024, None, None)
    assert np.max(np.abs(tail)) > 0.002
    assert player.position_frames == 5000
    ambient.shutdown()


def test_existing_layer_keeps_its_cursor_when_other_layers_change(store, tmp_path):
    source = store.import_recording(_write_tone(tmp_path / "sustain.wav", duration=3.0))
    layer = AmbientLayer(source.id, level=100, uid="keep")
    mix = AmbientMix("mix", "保留声层", 0, 70, [layer])
    engine = AmbientAudioEngine(store)
    try:
        engine.set_mix(mix, rate=48000)
        _wait(engine)
        _render(engine, 48)
        state = engine._states[0]
        cursor = state.loop_cursor
        mix.layers.append(AmbientLayer("white", level=0, uid="new"))
        engine.set_mix(mix, rate=48000)
        _wait(engine)
        assert np.max(np.abs(_render(engine, 1)[0])) > 0.01
        assert engine._states[0] is state and state.loop_cursor == cursor + 1024

        mix.layers.pop()
        engine.set_mix(mix, rate=44100)
        _wait(engine)
        _render(engine, 1)
        assert len(engine._states) == 1
        assert engine._states[0].loop_cursor == round((cursor + 1024) * 44100 / 48000) + 1024
    finally:
        engine.shutdown()


def test_long_recording_uses_bounded_windows_and_blends_the_loop_seam(store, tmp_path, monkeypatch):
    from merodita import ambient_audio

    monkeypatch.setattr(ambient_audio, "STREAM_AFTER_BYTES", 1)
    recording = store.import_recording(
        _write_tone(tmp_path / "long.wav", frequency=401.14, duration=16.1, rate=44100, channels=2)
    )
    engine = AmbientAudioEngine(store)
    mix = AmbientMix("mix", "长录音", 0, 60, [AmbientLayer(recording.id, level=100, uid="long")])
    try:
        engine.set_mix(mix, rate=48000)
        _wait(engine)
        _render(engine, 1)
        buffer = engine._states[0].buffers[0]
        assert isinstance(buffer, ambient_audio._StreamingRecording)
        assert engine.snapshot()["decode_cache_bytes"] == 0

        # Drive the offline callback at its real block cadence, with a worker
        # refill when this accelerated test passes the buffered window.
        for start in range(0, len(buffer), 1024):
            if start % buffer.chunk < 1024:
                engine._refill_streams()
            out = _render(engine, 1)[0]
            assert np.isfinite(out).all() and np.max(np.abs(out)) > 0
        assert engine.snapshot()["underrun_blocks"] == 0
        assert len(buffer.windows) <= 5
        buffer.requested = len(buffer) - 1
        buffer.fill()
        tail = buffer[len(buffer) - 1:len(buffer)][0]
        head = buffer[0:1][0]
        assert np.max(np.abs(tail - head)) < 0.02
    finally:
        engine.shutdown()
