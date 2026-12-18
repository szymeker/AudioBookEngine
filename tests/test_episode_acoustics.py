import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.compiler import compile_episode, compile_script
from audiobook_engine.markdown_import import map_markdown
from audiobook_engine.mixer import SAMPLE_RATE, write_mix
from audiobook_engine.preview import schedule_episode
from audiobook_engine.script import ProjectSettings
from audiobook_engine.script_input import InputFile

MS = SAMPLE_RATE // 1000


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "project.yaml").write_text(
        """\
schema_version: 1
episodes: {S01E01: .}
mode: automatic
cast: {tata: {name: Tata, voice: tata}}
synthesis: {provider: fake, model: test}
assets:
  knocks: {path: knocks.wav}
  towels: {path: towels.wav}
  empty: {path: empty.wav}
  screw: {path: screw.wav}
rooms:
  bathroom_towels: {impulse_response: towels}
  bathroom_empty: {impulse_response: empty}
""",
        encoding="utf-8",
    )
    (tmp_path / "production.yaml").write_text(
        """\
schema_version: 1
episode: S01E01
title: Acoustic test
language: pl
scenes:
  - id: experiment
    environment: bathroom_towels
    events:
      - {id: SHORT1, type: sfx, asset: knocks, mode: sequential, gain_db: -6, pause_after_ms: 60}
      - {id: EMPTY, type: environment, environment: bathroom_empty}
      - {id: LONG, type: sfx, asset: knocks, mode: sequential, gain_db: -6, pause_after_ms: 200}
      - {id: PREDICT, type: pause, duration_ms: 75}
      - {id: TOWELS, type: environment, environment: bathroom_towels}
      - {id: SHORT2, type: sfx, asset: knocks, mode: sequential, gain_db: -6}
  - id: sofa
    environment: studio
    events:
      - id: SONG
        type: recording
        character: tata
        transcript: |-
          Pierwszy wers.
          Drugi wers.
        delay_ms: 40
      - {id: SCREW, type: sfx, asset: screw, mode: sequential, pan: {start: -1, end: 1}}
      - {id: EMPTY2, type: environment, environment: bathroom_empty}
      - {id: BYPASS, type: sfx, asset: knocks, mode: sequential, reverb: false}
      - {id: LAST, type: sfx, asset: knocks, mode: overlay, anchor: {event: BYPASS, point: end}}
      - {id: STUDIO, type: environment, environment: studio}
      - {id: END, type: pause, duration_ms: 100}
""",
        encoding="utf-8",
    )
    knocks = np.zeros(65 * MS)
    knocks[[2 * MS, 24 * MS, 58 * MS]] = 0.125
    towels = np.zeros(40 * MS)
    towels[11 * MS] = 0.25
    empty = np.zeros((180 * MS, 2))
    empty[11 * MS] = (0.25, 0)
    empty[18 * MS] = (0, 0.25)
    empty[-1] = (0.5, 0.125)
    for asset, samples in (
        ("knocks", knocks), ("towels", towels), ("empty", empty),
        ("screw", np.repeat([[0.125, 0.25]], 1250 * MS, axis=0)),
    ):
        sf.write(tmp_path / f"{asset}.wav", samples, SAMPLE_RATE, subtype="FLOAT")
    (tmp_path / "overrides").mkdir()
    sf.write(tmp_path / "overrides/SONG.wav", np.full(150 * MS, 0.125), SAMPLE_RATE)
    return tmp_path


def run(workspace, *args):
    return CliRunner().invoke(app, ["--project", str(workspace), *args])


def edit_event(workspace, cue, **fields):
    path = workspace / "production.yaml"
    script = yaml.safe_load(path.read_bytes())
    event = next(event for scene in script["scenes"] for event in scene["events"] if event["id"] == cue)
    event.update(fields)
    path.write_text(yaml.safe_dump(script), encoding="utf-8")


def test_room_convolution_preserves_dry_timing_tails_and_stereo_movement(workspace):
    compilation = compile_episode("S01E01", workspace)
    timeline, clips = schedule_episode(compilation)
    cues = {event["id"]: event for event in timeline["events"]}
    stems = {track: workspace / f"stem-{track}.wav" for track in timeline["tracks"]}
    mix_path = workspace / "mix.wav"
    write_mix(mix_path, clips, timeline, stems=stems)
    mix = sf.read(mix_path)[0]
    effects = sf.read(stems["effects"])[0]
    np.testing.assert_allclose(sum(sf.read(path)[0] for path in stems.values()), mix, atol=1e-12, rtol=0)

    dry = sf.read(workspace / "knocks.wav")[0]
    dry_hash = sha256((workspace / "knocks.wav").read_bytes()).hexdigest()
    for cue, profile in (("SHORT1", "towels"), ("LONG", "empty"), ("SHORT2", "towels")):
        entry = cues[cue]
        assert entry["environment"] == f"bathroom_{profile}"
        assert entry["media_sha256"] == dry_hash
        assert entry["gain_db"] == -6
        impulse_path = workspace / f"{profile}.wav"
        assert entry["room"]["impulse_response_sha256"] == sha256(impulse_path.read_bytes()).hexdigest()
        start, end = entry["start_frame"], entry["end_frame"]
        assert end - start == len(dry)
        impulse = sf.read(impulse_path, always_2d=True)[0]
        expected = np.zeros((len(dry) + len(impulse) - 1, 2))
        expected[:len(dry)] = dry[:, None]
        for offset in np.flatnonzero(impulse.any(axis=1)):
            expected[offset:offset + len(dry)] += dry[:, None] * impulse[offset]
        actual = effects[start:entry["tail_end_frame"]]
        np.testing.assert_allclose(actual, expected * 10 ** (-6 / 20), atol=1e-12, rtol=0)
        np.testing.assert_allclose(actual[[2 * MS, 24 * MS, 58 * MS]], 0.125 * 10 ** (-6 / 20), atol=1e-12, rtol=0)

    tails = {cue: entry["tail_end_frame"] - entry["end_frame"]
             for cue, entry in cues.items() if "tail_end_frame" in entry}
    assert tails["LONG"] == 180 * MS - 1
    assert tails["SHORT1"] == tails["SHORT2"] == 40 * MS - 1
    assert not mix[cues["PREDICT"]["start_frame"]:cues["PREDICT"]["end_frame"]].any()
    assert cues["SONG"]["environment"] == "studio"
    assert cues["SHORT2"]["tail_end_frame"] > cues["SHORT2"]["end_frame"]

    screw = cues["SCREW"]
    assert screw["pan"] == {"start": -1, "end": 1}
    roll = effects[screw["start_frame"]:screw["end_frame"]]
    position = np.linspace(-1, 1, len(roll))
    np.testing.assert_allclose(roll[:, 0], 0.125 * (1 - np.maximum(0, position)), atol=1e-12, rtol=0)
    np.testing.assert_allclose(roll[:, 1], 0.25 * (1 + np.minimum(0, position)), atol=1e-12, rtol=0)

    bypass = cues["BYPASS"]
    assert bypass["environment"] == "bathroom_empty"
    assert "room" not in bypass
    np.testing.assert_array_equal(effects[bypass["start_frame"]:bypass["end_frame"]], np.tile(dry[:, None], (1, 2)))
    assert cues["LAST"]["start_frame"] == bypass["end_frame"] == cues["STUDIO"]["start_frame"]
    assert cues["LAST"]["tail_end_frame"] == timeline["total_frames"] > cues["END"]["end_frame"]
    assert np.max(effects[cues["END"]["end_frame"]:]) > 0.01


def test_recording_is_local_approved_and_independent_of_room(workspace):
    override = workspace / "overrides/SONG.wav"
    dry = override.read_bytes()
    missing = override.rename(workspace / "unavailable.wav")
    estimate = run(workspace, "estimate", "S01E01")
    assert estimate.exit_code == 0 and "Missing recordings (1): SONG" in estimate.output
    retake = run(workspace, "retake", "S01E01", "SONG", "--fake")
    assert retake.exit_code == 1 and "requires a local recording" in retake.output
    missing.rename(override)
    approved = run(workspace, "approve", "S01E01", "SONG")
    assert approved.exit_code == 0, approved.output

    compilation = compile_episode("S01E01", workspace)
    assert compilation.reading_copy == "Tata: Pierwszy wers.\nDrugi wers.\n"
    before, _ = schedule_episode(compilation)
    original = next(event for event in before["events"] if event["id"] == "SONG")
    edit_event(workspace, "SONG", reverb=True, pan=0.25)
    path = workspace / "production.yaml"
    script = yaml.safe_load(path.read_bytes())
    script["scenes"][1]["environment"] = "bathroom_towels"
    path.write_text(yaml.safe_dump(script), encoding="utf-8")
    result = run(workspace, "render", "S01E01")
    assert result.exit_code == 0, (result.output, result.exception)
    output = workspace / "output/timeline.json"
    previous = output.read_bytes()
    recording = next(event for event in json.loads(previous)["events"] if event["id"] == "SONG")
    assert recording["take"]["approved_at"]
    assert recording["take"] == original["take"]
    assert recording["transcript"] == "Pierwszy wers.\nDrugi wers."
    assert recording["media_sha256"] == sha256(dry).hexdigest()
    assert recording["room"]["impulse_response"] == "towels"
    assert (workspace / recording["take"]["path"]).read_bytes() == override.read_bytes() == dry

    edit_event(workspace, "SONG", transcript="Zmieniony tekst.")
    result = run(workspace, "render", "S01E01")
    assert result.exit_code == 1 and "stale approval" in result.stderr
    assert output.read_bytes() == previous


@pytest.mark.parametrize(
    ("cue", "fields", "message"),
    [
        ("EMPTY", {"environment": "unregistered"}, "unknown environment 'unregistered'"),
        ("SCREW", {"pan": {"start": -2, "end": 1}}, "greater than or equal to -1"),
        ("SONG", {"transcript": "  "}, "transcript"),
    ],
)
def test_invalid_acoustic_settings_report_source_location(workspace, cue, fields, message):
    edit_event(workspace, cue, **fields)
    result = run(workspace, "validate", "S01E01")
    assert result.exit_code == 1 and f"{workspace / 'production.yaml'}:" in result.stderr
    assert message in result.stderr


def test_missing_impulse_preserves_preview(workspace):
    first = run(workspace, "render", "S01E01")
    assert first.exit_code == 0, first.output
    output = workspace / "output"
    before = {name: (output / name).read_bytes() for name in ("preview.wav", "timeline.json")}
    (workspace / "empty.wav").unlink()
    result = run(workspace, "render", "S01E01")
    assert result.exit_code == 1
    assert f"{workspace / 'production.yaml'}:" in result.stderr
    assert "LONG (knocks.wav): room impulse response 'empty'" in result.stderr
    assert all((output / name).read_bytes() == data for name, data in before.items())


def test_synthetic_episode_preserves_placeholder_script_including_both_verses():
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "s01e01_synthetic"
    settings = ProjectSettings.model_validate(yaml.safe_load((fixture / "project.yaml").read_bytes()))
    source = InputFile.read(fixture / "source.md")
    imported = map_markdown(source, settings.cast, scene_id="synthetic", environment="studio")
    compilation = compile_script("S01E01", fixture)
    expected = [(cue.character, cue.text) for cue in imported.events if cue.type == "dialogue"]
    actual = [
        (event["character"], event["text"] if event["type"] == "dialogue" else event["transcript"])
        for scene in compilation.plan["scenes"] for event in scene["events"]
        if event["type"] in ("dialogue", "recording")
    ]
    assert expected == actual
    assert {speaker for speaker, _ in actual} == {"funia", "julka", "leon", "tata"}
