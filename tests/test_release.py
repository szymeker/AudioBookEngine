import json
import shutil
from base64 import b64decode
from hashlib import file_digest
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from typer.testing import CliRunner

from audiobook_engine import build
from audiobook_engine.cli import app
from audiobook_engine.compiler import compile_episode

RATE = 48000
WITH_FFMPEG = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required for release integration")


def _digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def _cli(project, *args, succeeds=True):
    result = CliRunner().invoke(app, ["--project", str(project), *args])
    assert (result.exit_code == 0) == succeeds, (result.output, result.exception)
    return result.output


def _candidate(project):
    output = _cli(project, "build", "EP", "--release")
    build_id = output.split("Release build ID: ")[1].splitlines()[0]
    return project / "output" / "review" / build_id


def _tone(path, seconds, frequency, *, gap=False):
    time = np.arange(round(seconds * RATE)) / RATE
    wave = 0.06 * np.sin(2 * np.pi * frequency * time)
    if gap:
        wave[RATE:RATE + RATE // 2] = 0
    sf.write(path, wave, RATE, subtype="PCM_24")


@pytest.fixture
def workspace(tmp_path):
    project = tmp_path / "source"
    project.mkdir()
    (project / "overrides").mkdir()
    (project / "production.yaml").write_text(
        """\
schema_version: 1
episode: EP
title: Próba wydania
language: pl
scenes:
  - id: opening
    environment: studio
    events:
      - {id: F001, type: dialogue, character: funia, emotion: neutral, text: "Jak brzmią kroki?"}
      - {id: P01, type: pause, duration_ms: 400}
  - id: reply
    environment: room
    events:
      - id: T001
        type: recording
        character: tata
        transcript: |
          Tu słychać kroki.
          A tu śpiewam.
      - {id: FX01, type: sfx, asset: footsteps, mode: overlay, anchor: {event: T001}, gain_db: -12}
""",
        encoding="utf-8",
    )
    (project / "source.md").write_text("Próba wydania\n", encoding="utf-8")
    _tone(project / "overrides/F001.wav", 2, 477, gap=True)
    _tone(project / "overrides/T001.wav", 2.4, 420)
    _tone(project / "steps.wav", 0.5, 550)
    sf.write(project / "room.wav", np.array([0.3, 0, 0.02]), RATE, subtype="FLOAT")
    (project / "art.png").write_bytes(b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2kAAAAASUVORK5CYII="
    ))
    files = ("overrides/F001.wav", "overrides/T001.wav", "steps.wav", "room.wav", "art.png")
    (project / "project.yaml").write_text(
        yaml.safe_dump({
            "schema_version": 1,
            "episodes": {"EP": "."},
            "emotions": {"neutral": {}},
            "cast": {"funia": {"name": "Funia"}, "tata": {"name": "Tata"}},
            "assets": {"footsteps": {"path": "steps.wav"}, "room-ir": {"path": "room.wav"}},
            "rooms": {"room": {"impulse_response": "room-ir"}},
            "release": {
                "cover": "art.png",
                "media": {
                    _digest(project / path): {"source": f"Test source {path}", "rights": "Test clearance"}
                    for path in files
                },
            },
        }),
        encoding="utf-8",
    )
    return project


@WITH_FFMPEG
def test_release_round_trip_and_stale_listening_approval(workspace, tmp_path):
    _cli(workspace, "approve", "EP", "--take-set")
    candidate = _candidate(workspace)
    assert "No listening approval" in _cli(workspace, "release", "EP", succeeds=False)
    _cli(workspace, "approve", "EP", "--mix", candidate.name, "--reviewer", "Test listener", "--notes", "Checked")
    _cli(workspace, "release", "EP")
    output = workspace / "output" / candidate.name
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert manifest["build_id"] == candidate.name
    assert manifest["listening_approval"]["reviewer"] == "Test listener"
    assert manifest["listening_approval"]["notes"] == "Checked"
    assert manifest["usage"] == dict.fromkeys(
        ("estimated_credits", "reported_credits", "settled_credits", "held_credits"), 0,
    )
    assert {
        "master.wav", "distribution.mp3", "preview.mp3", "transcript.txt", "subtitles.srt", "timeline.json",
        "qc-report.html", "qc-report.json", "pre-master.wav", "cover.png",
    } <= manifest["files"].keys()
    assert _digest(output / "cover.png") == _digest(workspace / "art.png")
    assert all(_digest(output / name) == digest for name, digest in manifest["files"].items())
    _cli(workspace, "release", "EP")
    assert json.loads((output / "manifest.json").read_bytes()) == manifest
    qc = manifest["qc"]
    assert qc["mastering"]["passes"] == 2
    for name in ("master.wav", "distribution.mp3", "preview.mp3"):
        assert qc["audio"][name]["integrated_lufs"] == pytest.approx(-16, abs=0.5)
        assert qc["audio"][name]["true_peak_dbtp"] <= -1
    assert qc["silence_review"]["intentional_intervals"][0]["cue"] == "P01"
    gap, = qc["silence_review"]["unexplained_intervals"]
    assert gap["start_frame"] == pytest.approx(RATE, abs=1)
    assert gap["end_frame"] == pytest.approx(RATE * 3 // 2, abs=1)
    assert (output / "subtitles.srt").read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:02,000\nFunia: Jak brzmią kroki?\n\n"
        "2\n00:00:02,400 --> 00:00:04,800\nTata: Tu słychać kroki.\nA tu śpiewam.\n"
    )
    assert {use["role"] for provenance in manifest["revision"]["media"].values() for use in provenance["uses"]} == {
        "dialogue", "effects", "impulse_response", "artwork",
    }

    backup = tmp_path / "backup"
    shutil.copytree(workspace, backup, ignore=shutil.ignore_patterns("output"))
    restored = tmp_path / "clean" / "workspace"
    shutil.copytree(backup, restored)
    assert _candidate(restored).name == candidate.name
    _cli(restored, "release", "EP")
    rebuilt = restored / "output" / candidate.name
    for filename in ("transcript.txt", "timeline.json"):
        assert (rebuilt / filename).read_bytes() == (output / filename).read_bytes()
    np.testing.assert_array_equal(
        sf.read(rebuilt / "master.wav", dtype="int32")[0], sf.read(output / "master.wav", dtype="int32")[0],
    )

    script = workspace / "production.yaml"
    script.write_text(script.read_text(encoding="utf-8").replace("gain_db: -12", "gain_db: -15"), encoding="utf-8")
    assert "Listening approval is stale" in _cli(workspace, "release", "EP", succeeds=False)
    assert "candidate is stale" in _cli(
        workspace, "approve", "EP", "--mix", candidate.name, "--reviewer", "Test listener", succeeds=False,
    )
    plan = compile_episode("EP", workspace).plan
    for event in (event for scene in plan["scenes"] for event in scene["events"] if "take" in event):
        assert event["take"]["id"] == manifest["revision"]["selected_takes"][event["id"]]["id"]
        assert event["take"]["approved_at"]
    revised = _candidate(workspace)
    assert revised.name != candidate.name
    _cli(workspace, "approve", "EP", "--mix", revised.name, "--reviewer", "Test listener")
    _cli(workspace, "release", "EP")
    assert (workspace / "output" / revised.name / "manifest.json").is_file()
    assert all(_digest(output / name) == digest for name, digest in manifest["files"].items())

    production = _cli(workspace, "video", "sources", "EP", "--match-mp3", str(output / "distribution.mp3"))
    assert candidate.name[:12] in production and revised.name[:12] in production
    assert "Próba wydania" in production and "4.800 s" in production
    assert production.count("[MP3 match]") == 1
    assert f"{candidate.name[:12]}  Próba wydania  4.800 s [MP3 match]" in production

    master = output / "master.wav"
    original = sf.info(master)
    _tone(master, original.frames / original.samplerate, 333)
    remaining = _cli(workspace, "video", "sources", "EP")
    assert f"Rejected {candidate.name}" in remaining and "master.wav is missing or has changed" in remaining
    assert f"{revised.name[:12]}  Próba wydania" in remaining


def test_requires_provenance_for_current_media_and_blocks_marked_fixtures(workspace):
    project = workspace / "project.yaml"
    config = yaml.safe_load(project.read_bytes())
    ir_hash = _digest(workspace / "room.wav")
    config["release"]["media"].pop(ir_hash)
    project.write_text(yaml.safe_dump(config), encoding="utf-8")
    result = _cli(workspace, "build", "EP", "--release", succeeds=False)
    assert "T001 (room.wav): missing release provenance" in result
    assert ir_hash in result
    assert list((workspace / "output/release-failures").glob("*/qc-report.html"))

    config["release"]["media"][ir_hash] = {"source": "Fixture", "rights": "Test", "synthetic": True}
    project.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert "T001 (room.wav): synthetic media" in _cli(workspace, "build", "EP", "--release", succeeds=False)

    demo = Path(__file__).resolve().parents[1] / "docs" / "examples"
    fixture = workspace / "fixture"
    shutil.copytree(demo, fixture, ignore=shutil.ignore_patterns(".audiobook", "output"))
    assert "project is marked synthetic" in _cli(fixture, "build", "DEMO", "--release", succeeds=False)


def test_release_blocks_fake_provider_take(workspace):
    project = workspace / "project.yaml"
    config = yaml.safe_load(project.read_bytes())
    config["mode"] = "hybrid"
    config["cast"]["funia"]["voice"] = "test-voice"
    config["synthesis"] = {"provider": "fake", "model": "tone"}
    project.write_text(yaml.safe_dump(config), encoding="utf-8")
    (workspace / "overrides/F001.wav").unlink()
    _cli(workspace, "generate", "EP", "--fake")
    assert "F001: offline fake-provider takes cannot be released" in _cli(
        workspace, "build", "EP", "--release", succeeds=False,
    )


@WITH_FFMPEG
def test_release_rejects_bad_decoded_mp3_and_keeps_previous_release(workspace, monkeypatch):
    first = _candidate(workspace)
    _cli(workspace, "approve", "EP", "--mix", first.name, "--reviewer", "Test listener")
    _cli(workspace, "release", "EP")
    output = workspace / "output" / first.name
    saved = {path.name: _digest(path) for path in output.iterdir()}
    ffmpeg = build._ffmpeg

    def quieter_mp3(executable, source, *args):
        if args[-1].endswith("distribution.mp3"):
            return ffmpeg(executable, source, "-af", "volume=-5dB", *args)
        return ffmpeg(executable, source, *args)

    monkeypatch.setattr(build, "_ffmpeg", quieter_mp3)
    result = _cli(workspace, "build", "EP", "--release", succeeds=False)
    assert "distribution.mp3 measures" in result
    report_path, = (workspace / "output/release-failures").glob("*/qc-report.json")
    report = json.loads(report_path.read_bytes())
    assert report["audio"]["master.wav"]["integrated_lufs"] == pytest.approx(-16, abs=0.5)
    assert report["audio"]["distribution.mp3"]["integrated_lufs"] == pytest.approx(-21, abs=0.5)
    assert {path.name: _digest(path) for path in output.iterdir()} == saved
    assert list(first.parent.iterdir()) == [first]

    (first / "transcript.txt").write_text("Changed after approval", encoding="utf-8")
    assert "is missing or has changed" in _cli(workspace, "release", "EP", succeeds=False)
    assert {path.name: _digest(path) for path in output.iterdir()} == saved
