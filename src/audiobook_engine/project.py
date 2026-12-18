"""Load a project manifest and resolve paths in its workspace."""

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

PROJECT_ENV = "AUDIOBOOK_PROJECT"


class ProjectError(Exception):
    """The selected project could not be loaded."""


@dataclass(frozen=True)
class Project:
    manifest: Path
    settings: dict[object, object]

    @property
    def root(self) -> Path:
        return self.manifest.parent

    def resolve_media_path(self, path: str | Path) -> Path:
        return (self.root / Path(path).expanduser()).resolve()


def find_project_manifest(selection: str | Path | None = None) -> Path:
    """Resolve an explicit manifest or workspace, or use AUDIOBOOK_PROJECT."""
    if selection is None:
        selection = os.environ.get(PROJECT_ENV)
    if not selection:
        raise ProjectError(f"Set {PROJECT_ENV} or pass --project with a path to project.yaml.")

    manifest = Path(selection)
    try:
        manifest = manifest.expanduser()
        if manifest.is_dir():
            manifest /= "project.yaml"
        return manifest.resolve()
    except (OSError, RuntimeError) as exc:
        raise ProjectError(f"Could not resolve {manifest}: {exc}") from exc


def load_project(selection: str | Path | None = None) -> Project:
    """Load the project mapping for the bootstrap checks."""
    manifest = find_project_manifest(selection)
    try:
        with manifest.open(encoding="utf-8") as source:
            settings = yaml.safe_load(source)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ProjectError(f"Could not load {manifest}: {exc}") from exc

    if not isinstance(settings, dict):
        raise ProjectError(f"{manifest} must contain a YAML mapping.")
    return Project(manifest, settings)
