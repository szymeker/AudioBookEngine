"""Check the local requirements for an audiobook workspace."""

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from audiobook_engine.project import ProjectError, load_project

_REQUIRED_CODECS = {
    "encoders": (("pcm_s24le",), ("libmp3lame",)),
    "decoders": (("pcm_s24le",), ("mp3", "mp3float")),
}


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def check_environment(project: str | Path | None = None) -> list[Check]:
    """Check the workspace, tools and audio codecs without contacting providers."""
    try:
        workspace = Check("Workspace", True, str(load_project(project).manifest))
    except ProjectError as exc:
        workspace = Check("Workspace", False, str(exc))

    ffmpeg, executable = _check_tool("ffmpeg", "FFmpeg")
    ffprobe, _ = _check_tool("ffprobe", "ffprobe")
    checks = [workspace, ffmpeg, ffprobe]
    if executable and ffmpeg.ok:
        checks.extend(_check_codecs(executable, kind) for kind in _REQUIRED_CODECS)
    return checks


def _tool_output(executable: str, option: str) -> str:
    return subprocess.run(
        [executable, option],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    ).stdout


def _check_tool(command: str, name: str) -> tuple[Check, str | None]:
    executable = shutil.which(command)
    if executable is None:
        return Check(name, False, f"{command} was not found on PATH."), None
    try:
        output = _tool_output(executable, "-version").strip().splitlines()
    except (OSError, subprocess.SubprocessError) as exc:
        return Check(name, False, str(exc)), executable
    return Check(name, True, output[0] if output else executable), executable


def _check_codecs(executable: str, kind: str) -> Check:
    name = f"FFmpeg {kind}"
    try:
        listing = _tool_output(executable, f"-{kind}")
    except (OSError, subprocess.SubprocessError) as exc:
        return Check(name, False, str(exc))

    available = set()
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) >= 2 and len(fields[0]) == 6 and fields[0].startswith("A"):
            available.add(fields[1])

    missing = []
    found = []
    for alternatives in _REQUIRED_CODECS[kind]:
        codec = next((codec for codec in alternatives if codec in available), None)
        if codec is None:
            missing.append(" or ".join(alternatives))
        else:
            found.append(codec)
    if missing:
        return Check(name, False, f"Missing {', '.join(missing)}.")
    return Check(name, True, ", ".join(found))
