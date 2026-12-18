import socket
from pathlib import Path

import pytest
from pytest_socket import SocketBlockedError
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.project import PROJECT_ENV, ProjectError, load_project

runner = CliRunner()


@pytest.fixture
def manifest(tmp_path: Path) -> Path:
    workspace = tmp_path / "series workspace"
    workspace.mkdir()
    project = workspace / "project.yaml"
    project.write_text("episodes: {}\n", encoding="utf-8")
    return project


def write_tool(path: Path, script: str) -> None:
    path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def media_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setenv("PATH", str(tools))
    write_tool(
        tools / "ffmpeg",
        """case "$1" in
            -version) printf 'ffmpeg version test\\n' ;;
            -encoders) printf ' A....D pcm_s24le PCM\\n A....D libmp3lame MP3\\n' ;;
            -decoders) printf ' A....D pcm_s24le PCM\\n A....D mp3float MP3\\n' ;;
            *) exit 2 ;;
        esac""",
    )
    write_tool(tools / "ffprobe", "test \"$1\" = -version && printf 'ffprobe version test\\n'")
    return tools


def test_help_without_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PROJECT_ENV, raising=False)
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0, result.output
    assert "doctor" in result.output
    assert "--project" in result.output


def test_project_and_media_paths_from_another_directory(
    manifest: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv(PROJECT_ENV, f"../{manifest.parent.name}")
    project = load_project()

    assert project.manifest == manifest
    assert project.settings == {"episodes": {}}
    assert project.resolve_media_path("audio-library/Wstęp.wav") == (
        manifest.parent / "audio-library" / "Wstęp.wav"
    )
    assert project.resolve_media_path(elsewhere / "outside.wav") == elsewhere / "outside.wav"


@pytest.mark.parametrize("contents", ["episodes: [", "- episode"])
def test_invalid_project_reports_manifest(manifest: Path, contents: str) -> None:
    manifest.write_text(contents, encoding="utf-8")

    with pytest.raises(ProjectError, match="project.yaml"):
        load_project(manifest)


def test_doctor_prefers_explicit_project(
    manifest: Path, tmp_path: Path, media_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(PROJECT_ENV, "missing-project.yaml")
    selection = str(manifest.relative_to(tmp_path))
    result = runner.invoke(app, ["--project", selection, "doctor"])

    assert result.exit_code == 0, result.output
    assert f"[OK] Workspace: {manifest}" in result.output
    assert "[OK] FFmpeg encoders: pcm_s24le, libmp3lame" in result.output
    assert "[OK] FFmpeg decoders: pcm_s24le, mp3float" in result.output


def test_doctor_reports_missing_workspace_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv(PROJECT_ENV, raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1, result.output
    assert "[FAIL] Workspace: Set AUDIOBOOK_PROJECT or pass --project" in result.output
    assert "[FAIL] FFmpeg: ffmpeg was not found on PATH." in result.output
    assert "[FAIL] ffprobe: ffprobe was not found on PATH." in result.output


def test_doctor_reports_missing_codec_and_broken_probe(
    manifest: Path, media_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PROJECT_ENV, str(manifest))
    write_tool(
        media_tools / "ffmpeg",
        """case "$1" in
            -version) printf 'ffmpeg version test\\n' ;;
            -encoders) printf ' A....D pcm_s24le PCM\\n' ;;
            -decoders) printf ' A....D pcm_s24le PCM\\n A....D mp3 MP3\\n' ;;
            *) exit 2 ;;
        esac""",
    )
    write_tool(media_tools / "ffprobe", "exit 2")
    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1, result.output
    assert f"[OK] Workspace: {manifest}" in result.output
    assert "[FAIL] ffprobe:" in result.output
    assert "[FAIL] FFmpeg encoders: Missing libmp3lame." in result.output
    assert "[OK] FFmpeg decoders: pcm_s24le, mp3" in result.output


@pytest.mark.filterwarnings(r"ignore:A test tried to use socket\.socket\.:UserWarning")
def test_network_sockets_are_disabled() -> None:
    with pytest.raises(SocketBlockedError):
        socket.socket()
