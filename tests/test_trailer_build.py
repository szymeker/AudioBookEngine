import json
import shutil
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from typer.testing import CliRunner

from audiobook_engine import build as builder
from audiobook_engine.cli import app

TRAILER = Path(__file__).resolve().parents[1] / "fixtures" / "Funiu_TRAILER_AudiobookEngine_v1"
EFFECTS = {
    "01_Biuro.wav": 2,
    "S01E01_Stolek_B_dlugi.wav": 2,
    "S01E01_Stolek_A_krotki.wav": 1,
    "TRAILER_Papier_truskawka.wav": 1,
}
TAKES = {"F001": 5, "J001": 4, "L001": 7, "F002": 5, "FI001": 3, "F003": 8}
RATE = 48000


@pytest.fixture
def workspace(tmp_path):
    project = tmp_path / "trailer project"
    shutil.copytree(TRAILER, project, ignore=shutil.ignore_patterns("output", "assets", "overrides"))
    return project


def _build(project):
    return CliRunner().invoke(app, ["--project", str(project), "build", "TRAILER"])


def _write_tone(path, seconds, frequency):
    path.parent.mkdir(parents=True, exist_ok=True)
    time = np.arange(seconds * RATE) / RATE
    sf.write(path, 0.06 * np.sin(2 * np.pi * frequency * time), RATE, subtype="PCM_24")


def test_missing_trailer_media_reports_all_cues_before_export(workspace, monkeypatch):
    def unexpected_process(*args, **kwargs):
        pytest.fail("a missing cue reached an external process")

    monkeypatch.setattr(builder.subprocess, "run", unexpected_process)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    result = _build(workspace)

    assert result.exit_code == 1, result.output
    for cue, filename in zip(("FX001", "FX002", "FX003", "FX004"), EFFECTS):
        assert f"{cue} (assets/sfx/{filename}): media file is missing" in result.stderr
    for cue in TAKES:
        assert f"{cue}: missing local take" in result.stderr
        assert f"overrides/{cue}.wav" in result.stderr
    assert not (workspace / "episodes/TRAILER/output").exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required for MP3 integration")
def test_trailer_listening_build(workspace, monkeypatch):
    episode = workspace / "episodes/TRAILER"
    for frequency, (name, seconds) in enumerate(EFFECTS.items(), start=400):
        _write_tone(workspace / "assets/sfx" / name, seconds, frequency)
    for frequency, (cue, seconds) in enumerate(TAKES.items(), start=600):
        _write_tone(episode / "overrides" / f"{cue}.wav", seconds, frequency)

    result = _build(workspace)
    assert result.exit_code == 0, (result.output, result.exception)
    output = episode / "output/build"
    report = json.loads((output / "qc-report.json").read_bytes())
    timeline = json.loads((output / "timeline.json").read_bytes())
    master = output / "master.wav"
    mp3 = output / "preview.mp3"

    assert report["duration_target"] == {"min_ms": 35000, "max_ms": 45000}
    assert report["duration_seconds"] == 40
    assert report["total_frames"] == timeline["total_frames"] == 40 * RATE
    assert report["speakers"] == {
        "funia": ["F001", "F002", "F003"], "julka": ["J001"], "leon": ["L001"], "fioletka": ["FI001"],
    }
    assert report["warnings"] == []

    intro = timeline["events"][0]
    assert (intro["id"], intro["start_frame"], intro["end_frame"]) == ("FX001", 0, 96000)
    assert intro["media_path"] == "assets/sfx/01_Biuro.wav"
    pause = next(event for event in timeline["events"] if event["id"] == "P001")
    assert (pause["start_frame"], pause["end_frame"]) == (21 * RATE, 23 * RATE)
    with sf.SoundFile(master) as audio:
        assert audio.format in ("WAV", "WAVEX")
        assert (audio.subtype, audio.samplerate, audio.channels) == ("PCM_24", RATE, 2)
        audio.seek(pause["start_frame"])
        assert not audio.read(96000, dtype="int32").any()
        assert audio.read(100, dtype="int32").any()

    assert timeline["wav_sha256"] == sha256(master.read_bytes()).hexdigest()
    assert sf.info(mp3).format == "MP3"
    for path in (master, mp3):
        measured = report["audio"][path.name]
        assert measured["sha256"] == sha256(path.read_bytes()).hexdigest()
        assert measured["integrated_lufs"] == pytest.approx(-16, abs=0.5)
        assert measured["true_peak_dbtp"] <= -1

    previous = {path.name: path.read_bytes() for path in output.iterdir()}
    ffmpeg = builder._ffmpeg

    def fail_mp3_encoding(executable, source, *args):
        if "libmp3lame" in args:
            raise builder.BuildError("test MP3 encoder failure")
        return ffmpeg(executable, source, *args)

    monkeypatch.setattr(builder, "_ffmpeg", fail_mp3_encoding)
    result = _build(workspace)
    assert result.exit_code == 1 and "test MP3 encoder failure" in result.stderr
    assert {path.name: path.read_bytes() for path in output.iterdir()} == previous

    monkeypatch.setattr(builder, "_ffmpeg", ffmpeg)
    script = episode / "production.yaml"
    script.write_text(script.read_text(encoding="utf-8").replace("max_ms: 45000", "max_ms: 39000"), encoding="utf-8")
    result = _build(workspace)
    assert result.exit_code == 0, (result.output, result.exception)
    report = json.loads((output / "qc-report.json").read_bytes())
    assert report["warnings"] == ["Runtime 40.000 s is outside 35–39 s."]
    assert (output / "master.wav").read_bytes() == previous["master.wav"]
    previous = {path.name: path.read_bytes() for path in output.iterdir()}

    (episode / "overrides/L001.wav").unlink()
    result = _build(workspace)
    assert result.exit_code == 1 and "L001: missing local take" in result.stderr
    assert {path.name: path.read_bytes() for path in output.iterdir()} == previous
