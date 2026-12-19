import json
import shutil
import struct
import wave
from pathlib import Path

import pytest
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.project import PROJECT_ENV

DEMO = Path(__file__).resolve().parents[1] / "docs" / "examples"
runner = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    project = tmp_path / "demo project"
    project.mkdir()
    for name in ("project.yaml", "production.yaml", "source.md"):
        shutil.copyfile(DEMO / name, project / name)
    for directory in ("media", "overrides"):
        shutil.copytree(DEMO / directory, project / directory)
    return project


def _render(workspace: Path):
    return runner.invoke(app, ["--project", str(workspace), "render", "DEMO"])


def _timeline(workspace: Path) -> dict:
    return json.loads((workspace / "output" / "timeline.json").read_bytes())


def _pcm16_at(path: Path, frame: int) -> tuple[int, int]:
    with wave.open(str(path), "rb") as source:
        assert (source.getframerate(), source.getnchannels(), source.getsampwidth()) == (48000, 2, 2)
        source.setpos(frame)
        return struct.unpack("<hh", source.readframes(1))


def _pcm24_at(pcm: bytes, frame: int) -> tuple[int, int]:
    start = frame * 6
    left = int.from_bytes(pcm[start:start + 3], "little", signed=True)
    right = int.from_bytes(pcm[start + 3:start + 6], "little", signed=True)
    return left, right


def test_demo_preview_exact_frames_and_repeatable_pcm(workspace, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(PROJECT_ENV, workspace.name)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))

    result = runner.invoke(app, ["render", "DEMO"])
    assert result.exit_code == 0, result.output

    timeline = _timeline(workspace)
    assert timeline["schema_version"] == 1
    assert timeline["episode"] == "DEMO"
    assert timeline["sample_rate"] == 48000
    assert timeline["total_frames"] == 312000
    assert [
        (event["id"], event["start_frame"], event["end_frame"], event["cursor_after_frame"])
        for event in timeline["events"]
    ] == [
        ("SIG01", 0, 96000, 96000),
        ("F001", 96000, 144000, 158400),
        ("FX01", 158400, 216000, 158400),
        ("L001", 177600, 216000, 216000),
        ("P01", 216000, 312000, 312000),
    ]

    preview_path = workspace / "output" / "preview.wav"
    with wave.open(str(preview_path), "rb") as audio:
        assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (48000, 2, 3)
        assert audio.getnframes() == 312000
        pcm = audio.readframes(audio.getnframes())
    assert pcm[144000 * 6:158400 * 6] == bytes(14400 * 6)
    assert pcm[216000 * 6:] == bytes(96000 * 6)
    left, right = _pcm24_at(pcm, 97000)
    assert left == right != 0

    for frame in (159007, 177831, 181853, 213481):
        steps = _pcm16_at(workspace / "media" / "footsteps.wav", frame - 158400)
        leon = (
            _pcm16_at(workspace / "overrides" / "L001.wav", frame - 177600)
            if frame >= 177600 else (0, 0)
        )
        for actual, voice, effect in zip(_pcm24_at(pcm, frame), leon, steps):
            assert effect != 0
            expected = (voice + effect * 10 ** (-18 / 20)) * 256
            assert actual == pytest.approx(expected, abs=1)

    result = _render(workspace)
    assert result.exit_code == 0, result.output
    with wave.open(str(preview_path), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == pcm
    assert _timeline(workspace) == timeline


def test_overlay_delay_and_tail_past_final_pause(workspace):
    footsteps = workspace / "media" / "footsteps.wav"
    with wave.open(str(footsteps), "rb") as source:
        params = source.getparams()
        samples = source.readframes(params.nframes)
    with wave.open(str(footsteps), "wb") as target:
        target.setparams(params)
        target.writeframes(samples * 3)
    script = workspace / "production.yaml"
    script.write_text(
        script.read_text(encoding="utf-8").replace("mode: overlay", "mode: overlay\n        delay_ms: 50"),
        encoding="utf-8",
    )

    result = _render(workspace)
    assert result.exit_code == 0, result.output
    timeline = _timeline(workspace)
    footsteps_event = timeline["events"][2]
    assert timeline["events"][-1]["end_frame"] == 312000
    assert footsteps_event["cursor_after_frame"] == 158400
    assert footsteps_event["start_frame"] == 160800
    assert footsteps_event["end_frame"] == timeline["total_frames"] == 333600
    with wave.open(str(workspace / "output" / "preview.wav"), "rb") as audio:
        assert audio.getnframes() == 333600
        audio.setpos(312000)
        assert any(audio.readframes(21600))


def test_shorter_media_duration_trims_the_end_and_advances_the_cursor(workspace):
    assert _render(workspace).exit_code == 0
    preview = workspace / "output" / "preview.wav"
    with wave.open(str(preview), "rb") as audio:
        intro = audio.readframes(24_000)
        audio.setpos(96_000)
        rest = audio.readframes(audio.getnframes())

    script = workspace / "production.yaml"
    script.write_text(
        script.read_text(encoding="utf-8").replace("duration_ms: 2000", "duration_ms: 500", 1),
        encoding="utf-8",
    )
    result = _render(workspace)
    assert result.exit_code == 0, result.output
    signature, dialogue, *_ = _timeline(workspace)["events"]
    assert signature["end_frame"] == dialogue["start_frame"] == 24_000
    with wave.open(str(preview), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == intro + rest


def test_media_errors_identify_cues_and_preserve_existing_preview(workspace):
    assert _render(workspace).exit_code == 0
    output = workspace / "output"
    previous = {path.name: path.read_bytes() for path in output.iterdir()}

    (workspace / "overrides" / "F001.wav").unlink()
    (workspace / "overrides" / "L001.wav").write_bytes(b"not audio")
    (workspace / "media" / "footsteps.wav").unlink()
    script = workspace / "production.yaml"
    script.write_text(
        script.read_text(encoding="utf-8").replace("duration_ms: 2000", "duration_ms: 2001", 1),
        encoding="utf-8",
    )

    result = _render(workspace)
    assert result.exit_code == 1, result.output
    assert all(f"{script}:" in line for line in result.stderr.splitlines())
    assert "F001" in result.stderr and "overrides/F001.wav" in result.stderr
    assert "L001" in result.stderr and "overrides/L001.wav" in result.stderr
    assert "FX01" in result.stderr and "media/footsteps.wav" in result.stderr
    assert "SIG01" in result.stderr and "96048 frames" in result.stderr and "96000 frames" in result.stderr
    assert {path.name: path.read_bytes() for path in output.iterdir()} == previous
