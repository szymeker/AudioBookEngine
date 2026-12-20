"""Find and verify the archived audio inputs for a video."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf

from audiobook_engine.build import BuildError
from audiobook_engine.project import Project, ProjectError, load_project
from audiobook_engine.release import read_exported_release_manifest, verify_release_files

_BUILD_ID = re.compile(r"[a-f0-9]{64}")
_SOURCE_FILES = ("manifest.json", "master.wav", "timeline.json", "subtitles.srt", "transcript.txt", "distribution.mp3")


@dataclass(frozen=True)
class AudioSource:
    build_id: str
    title: str
    directory: Path
    sample_rate: int
    total_frames: int
    distribution_sha256: str

    @property
    def duration_seconds(self) -> float:
        return self.total_frames / self.sample_rate


@dataclass(frozen=True)
class RejectedSource:
    build_id: str
    reason: str


def episode_directory(selected: Project, episode: str) -> Path:
    episodes = selected.settings.get("episodes")
    location = episodes.get(episode) if isinstance(episodes, dict) else None
    if not isinstance(location, str) or not location.strip():
        raise ProjectError(f"{selected.manifest}: missing episode directory for {episode!r}.")
    directory = (selected.root / location).resolve()
    if not directory.is_relative_to(selected.root):
        raise ProjectError(f"{selected.manifest}: the episode directory is outside the project.")
    return directory


def _episode_output(episode: str, project: str | Path | None) -> Path:
    selected = load_project(project)
    output = (episode_directory(selected, episode) / "output").resolve()
    if not output.is_relative_to(selected.root):
        raise ProjectError(f"{selected.manifest}: the episode output is outside the project.")
    return output


def _read_timing(directory: Path, episode: str) -> tuple[int, int]:
    try:
        timeline = json.loads((directory / "timeline.json").read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as exc:
        raise BuildError("Invalid timeline.json.") from exc
    if not isinstance(timeline, dict) or timeline.get("schema_version") != 1 or timeline.get("episode") != episode:
        raise BuildError("timeline.json has an unsupported schema or belongs to a different episode.")
    rate = timeline.get("sample_rate")
    frames = timeline.get("total_frames")
    if type(rate) is not int or rate <= 0 or type(frames) is not int or frames <= 0:
        raise BuildError("timeline.json must specify a positive sample rate and frame count.")
    try:
        master = sf.info(directory / "master.wav")
    except sf.SoundFileError as exc:
        raise BuildError(f"Could not read master.wav: {exc}") from exc
    if master.format not in {"WAV", "WAVEX", "RF64"}:
        raise BuildError("master.wav is not a WAV file.")
    if (master.samplerate, master.frames) != (rate, frames):
        raise BuildError(
            f"master.wav has {master.frames} frames at {master.samplerate} Hz. "
            f"timeline.json expects {frames} frames at {rate} Hz."
        )
    return rate, frames


def _read_source(output: Path, episode: str, build_id: str) -> AudioSource:
    directory = output / build_id
    if directory.is_symlink() or any((directory / name).is_symlink() for name in _SOURCE_FILES):
        raise BuildError("Audio source directories and files must not be symbolic links.")
    if not (directory / "manifest.json").is_file():
        raise BuildError("Exported audio release is missing manifest.json.")
    manifest = read_exported_release_manifest(directory, episode, build_id)
    title = manifest.get("title")
    if not isinstance(title, str) or not title.strip():
        raise BuildError("The audio release manifest is missing its title.")
    files = {name: manifest["files"][name] for name in _SOURCE_FILES if name != "manifest.json"}
    verify_release_files(directory, files)
    rate, frames = _read_timing(directory, episode)
    return AudioSource(build_id, title, directory, rate, frames, files["distribution.mp3"])


def read_audio_source(episode: str, build_id: str, project: str | Path | None = None) -> AudioSource:
    """Verify one explicitly selected release using only its archived inputs."""
    if not _BUILD_ID.fullmatch(build_id):
        raise BuildError("Use the full audio build ID.")
    return _read_source(_episode_output(episode, project), episode, build_id)


def list_audio_sources(
    episode: str, project: str | Path | None = None,
) -> tuple[list[AudioSource], list[RejectedSource]]:
    """Return verified exports and diagnostics for rejected build directories."""
    output = _episode_output(episode, project)
    try:
        entries = sorted(output.iterdir())
    except FileNotFoundError:
        return [], []
    sources = []
    rejected = []
    for entry in entries:
        if not _BUILD_ID.fullmatch(entry.name) or not (entry.is_dir() or entry.is_symlink()):
            continue
        try:
            sources.append(_read_source(output, episode, entry.name))
        except (BuildError, OSError) as exc:
            rejected.append(RejectedSource(entry.name, str(exc)))
    return sources, rejected
