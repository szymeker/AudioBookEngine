"""Resolve storyboard, artwork and handoff files in the selected workspace."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from audiobook_engine.script import FilePath, Identifier, NonBlank, StrictModel, Version1
from audiobook_engine.project import Project, load_project
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput
from audiobook_engine.video.sources import episode_directory


class VideoError(Exception):
    """The video inputs or workspace require attention."""


@dataclass(frozen=True)
class VideoWorkspace:
    project: Project
    episode: str
    directory: Path

    @classmethod
    def open(cls, episode: str, selection: str | Path | None) -> "VideoWorkspace":
        project = load_project(selection)
        return cls(project, episode, episode_directory(project, episode))

    def path(self, *parts: str) -> Path:
        return managed_path(self.directory, *parts)

    @property
    def visual(self) -> Path:
        return managed_path(self.project.root, "assets", "visual")


class VisualReference(StrictModel):
    description: NonBlank
    path: FilePath


class ReferenceCatalog(StrictModel):
    schema_version: Version1
    references: dict[Identifier, VisualReference]


def read_references(workspace: VideoWorkspace) -> dict[str, VisualReference]:
    path = managed_path(workspace.visual, "references.yaml")
    try:
        document = read_yaml(path)
    except FileNotFoundError:
        return {}
    return document.validate(ReferenceCatalog).references


def managed_path(root: Path, *parts: str) -> Path:
    path = root
    for part in parts:
        path /= part
        if path.is_symlink():
            raise VideoError(f"{path}: managed video paths must not be symbolic links.")
    return path


def contained_file(root: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise VideoError(f"{relative!r}: use a relative file path inside the input directory.")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise VideoError(f"{relative!r}: missing regular file inside the input directory.")
    return resolved


def read_yaml(path: Path) -> YamlInput:
    try:
        return YamlInput.parse(InputFile(path, path.read_bytes()))
    except ScriptError as exc:
        raise VideoError(str(exc)) from exc


def yaml_bytes(value: object) -> bytes:
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False).encode("utf-8")
