import json
import shutil
from hashlib import sha256

import numpy as np
import pytest
import soundfile as sf
import yaml
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.compiler import compile_episode
from audiobook_engine.mixer import write_mix
from audiobook_engine.preview import schedule_episode

RATE = 48000
MS = RATE // 1000


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "project.yaml").write_text(
        """\
schema_version: 1
episodes: {PROLOGUE: .}
cast:
  tata: {name: Tata}
  leon: {name: Leon}
  julka: {name: Julka}
emotions: {neutral: {}}
assets:
  intro: {path: intro.wav}
  low: {path: low.wav}
  squeak: {path: squeak.wav}
  third: {path: third.wav}
  bed: {path: bed.wav}
  score: {path: score.wav}
""",
        encoding="utf-8",
    )
    (tmp_path / "production.yaml").write_text(
        """\
schema_version: 1
episode: PROLOGUE
title: Synthetic chair replay test
language: pl
duration_target: {min_ms: 120000, max_ms: 180000}
tracks: {room: ambience, score: music}
music_ducking: {attenuation_db: 6.020599913279624, attack_ms: 50, release_ms: 50}
scenes:
  - id: recording
    environment: studio
    events:
      - {id: SIG, type: sfx, asset: intro, track: signatures, mode: sequential}
      - {id: T001, type: dialogue, character: tata, emotion: neutral, text: Nagrywam.}
      - id: L001
        type: dialogue
        character: leon
        emotion: neutral
        text: Słuchaj.
        mode: overlay
        anchor: {event: T001, point: end, offset_ms: -150}
      - {id: LOW, type: sfx, asset: low, mode: sequential}
      - {id: SQUEAK, type: sfx, asset: squeak, mode: sequential}
      - id: CLICK
        type: sfx
        asset: intro
        mode: overlay
        delay_ms: 25
        anchor: {event: L001}
  - id: playback
    environment: studio
    events:
      - {id: RLOW, type: sfx, asset: low, mode: sequential}
      - {id: RSQUEAK, type: sfx, asset: squeak, mode: sequential}
      - {id: WAIT, type: pause, duration_ms: 200}
      - {id: THIRD, type: sfx, asset: third, mode: sequential}
      - {id: J001, type: dialogue, character: julka, emotion: neutral, text: Gotowe!}
      - id: MUSIC
        type: music
        asset: score
        track: score
        anchor: {event: SIG}
      - id: ROOM
        type: ambience
        asset: bed
        track: room
        anchor: {event: J001, point: end, offset_ms: 25}
        duration_ms: 1200
        loop: true
        fade_in_ms: 50
        fade_out_ms: 100
""",
        encoding="utf-8",
    )
    (tmp_path / "overrides").mkdir()
    for cue, length in {"T001": 300, "L001": 250, "J001": 200}.items():
        sf.write(tmp_path / "overrides" / f"{cue}.wav", np.full(length * MS, 0.125), RATE)
    for asset, length, level in (
        ("intro", 100, 0.03125), ("low", 100, 0.0625), ("squeak", 120, 0.1875),
        ("third", 100, 0.25), ("score", 650, 0.125),
    ):
        sf.write(tmp_path / f"{asset}.wav", np.full(length * MS, level), RATE)
    # A two-channel loop with a changing sample value exposes phase and channel errors.
    phase = np.linspace(0.0625, 0.125, 73 * MS, endpoint=False)
    sf.write(tmp_path / "bed.wav", np.column_stack((phase, -phase / 2)), RATE, subtype="FLOAT")
    return tmp_path


def _edit(workspace, cue, **fields):
    path = workspace / "production.yaml"
    script = yaml.safe_load(path.read_bytes())
    event = next(event for scene in script["scenes"] for event in scene["events"] if event["id"] == cue)
    event.update(fields)
    path.write_text(yaml.safe_dump(script, allow_unicode=True), encoding="utf-8")


def test_offline_mix_alignment_and_chair_replays(workspace):
    compilation = compile_episode("PROLOGUE", workspace)
    assert compilation.reading_copy == "Tata: Nagrywam.\n\nLeon: Słuchaj.\n\nJulka: Gotowe!\n"
    timeline, clips = schedule_episode(compilation)
    cues = {event["id"]: event for event in timeline["events"]}
    for cue, expected in {
        "L001": (250, 500, 400), "CLICK": (275, 375, 620), "RLOW": (620, 720, 720),
        "RSQUEAK": (720, 840, 840), "WAIT": (840, 1040, 1040), "THIRD": (1040, 1140, 1140),
        "J001": (1140, 1340, 1340), "MUSIC": (0, 650, 1340), "ROOM": (1365, 2565, 1340),
    }.items():
        assert tuple(cues[cue][key] for key in ("start_frame", "end_frame", "cursor_after_frame")) == tuple(
            length * MS for length in expected
        )
    for original, replay, asset in (("LOW", "RLOW", "low"), ("SQUEAK", "RSQUEAK", "squeak")):
        expected = sha256((workspace / f"{asset}.wav").read_bytes()).hexdigest()
        assert cues[original]["media_sha256"] == cues[replay]["media_sha256"] == expected

    stems = {track: workspace / f"stem-{track}.wav" for track in timeline["tracks"]}
    mix_path = workspace / "pre-master.wav"
    write_mix(mix_path, clips, timeline, stems=stems)
    stem_audio = {}
    for track, path in stems.items():
        info = sf.info(path)
        assert (info.frames, info.samplerate, info.channels, info.subtype) == (2565 * MS, RATE, 2, "DOUBLE")
        stem_audio[track] = sf.read(path)[0]
    mix = sf.read(mix_path)[0]
    np.testing.assert_allclose(sum(stem_audio.values()), mix, rtol=0, atol=1e-12)
    preview = CliRunner().invoke(app, ["--project", str(workspace), "render", "PROLOGUE"])
    assert preview.exit_code == 0, (preview.output, preview.exception)
    np.testing.assert_allclose(sf.read(workspace / "output" / "preview.wav")[0], mix, rtol=0, atol=2**-23)
    assert not mix[840 * MS:1040 * MS].any()
    for track in ("dialogue-tata", "dialogue-leon"):
        assert stem_audio[track][300 * MS].tolist() == [0.125, 0.125]

    score = stem_audio["score"]
    for frame, level in ((0, 1), (75, 0.75), (100, 0.5), (400, 0.5), (525, 0.75), (550, 1), (650, 0)):
        np.testing.assert_allclose(score[frame * MS], 0.125 * level, rtol=0, atol=1e-12)

    bed = sf.read(workspace / "bed.wav")[0]
    room = stem_audio["room"][1365 * MS:]
    assert not room[[0, -1]].any()
    np.testing.assert_allclose(room[100 * MS], bed[27 * MS], rtol=0, atol=1e-12)
    np.testing.assert_allclose(room[25 * MS], bed[25 * MS] * (25 * MS / (50 * MS - 1)), atol=1e-12, rtol=0)
    index = 1150 * MS
    fade = (len(room) - 1 - index) / (100 * MS - 1)
    np.testing.assert_allclose(room[index], bed[index % len(bed)] * fade, atol=1e-12, rtol=0)


@pytest.mark.parametrize(
    ("cue", "fields", "message"),
    [
        ("L001", {"anchor": {"event": "J001"}}, "anchor must reference an earlier event"),
        ("L001", {"mode": "sequential"}, "anchor is only supported on overlay clips"),
        ("L001", {"pause_after_ms": 1}, "pause_after_ms is only supported on sequential clips"),
        ("ROOM", {"duration_ms": None}, "loop requires duration_ms"),
        ("ROOM", {"track": "missing"}, "unknown track 'missing'"),
        ("ROOM", {"track": "score"}, "requires track role 'ambience', found 'music'"),
        ("MUSIC", {"fade_in_ms": "10"}, "scenes.1.events.5.fade_in_ms: Input should be a valid integer"),
        ("L001", {"anchor": {"event": "T001", "offset_ms": -101}}, "anchor starts before frame zero (-48)"),
        ("L001", {"fade_out_ms": 251}, "fade_in_ms and fade_out_ms exceed the 12000-frame clip duration"),
    ],
)
def test_multitrack_errors_report_source_location(workspace, cue, fields, message):
    _edit(workspace, cue, **fields)
    result = CliRunner().invoke(app, ["--project", str(workspace), "render", "PROLOGUE"])
    assert result.exit_code == 1, (result.output, result.exception)
    assert f"{workspace / 'production.yaml'}:" in result.stderr
    assert message in result.stderr
    assert not (workspace / "output").exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required for build integration")
def test_build_publishes_aligned_stems_and_replaces_removed_tracks(workspace):
    command = ["--project", str(workspace), "build", "PROLOGUE"]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, (result.output, result.exception)
    output = workspace / "output" / "build"
    report = json.loads((output / "qc-report.json").read_bytes())
    assert report["duration_seconds"] == 2.565
    assert "Runtime 2.565 s is outside 120–180 s." in report["warnings"]
    assert list(report["speakers"]) == ["tata", "leon", "julka"]
    stems = report["pre_master"]["stems"]
    mix = sf.read(output / report["pre_master"]["mix"])[0]
    assert len(mix) == report["total_frames"]
    np.testing.assert_allclose(sum(sf.read(output / name)[0] for name in stems.values()), mix, atol=1e-12, rtol=0)

    _edit(workspace, "ROOM", track="ambience")
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, (result.output, result.exception)
    assert not (output / stems["room"]).exists()
    report = json.loads((output / "qc-report.json").read_bytes())
    assert (output / report["pre_master"]["stems"]["ambience"]).is_file()
