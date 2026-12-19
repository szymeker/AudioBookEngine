"""Manage Studio projects through the engine's existing YAML manifests."""

import fcntl
import os
import stat
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

import yaml
from pydantic import ValidationError

from audiobook_engine.output import publish_directory
from audiobook_engine.script import Performance, Production, ProjectSettings
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput
from audiobook_engine.studio.contracts import (
    CastMember, EpisodeAdd, EpisodeOrder, EpisodeRename, EpisodeSummary, FieldIssue, ProjectCreate,
    ProjectDetails, ProjectIssue, ProjectList, ProjectSummary, ProjectUpdate, StudioError,
)

MANIFEST_NAME = "project.yaml"
MAX_YAML_BYTES = 2 * 1024 * 1024


def _unsafe_path() -> StudioError:
    return StudioError(422, "unsafe_path", "A project path points outside its permitted directory.")


def _conflict() -> StudioError:
    return StudioError(409, "revision_conflict", "The project changed on disk. Reload it before saving.")


def _field(code: str, message: str, *path: str) -> StudioError:
    return StudioError(422, code, message, FieldIssue(path=["body", *path], code=code, message=message))


def _yaml_bytes(values: dict) -> bytes:
    data = yaml.safe_dump(values, allow_unicode=True, sort_keys=False).encode("utf-8")
    if len(data) > MAX_YAML_BYTES:
        raise StudioError(422, "manifest_too_large", "The project manifest exceeds the size limit.")
    return data


def read_input(path: Path) -> InputFile:
    # Nonblocking open keeps a damaged or replaced workspace file from hanging a request.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise StudioError(422, "invalid_project", "Expected a regular YAML file.")
        data = source.read(MAX_YAML_BYTES + 1)
    if len(data) > MAX_YAML_BYTES:
        raise StudioError(422, "manifest_too_large", "A project YAML file exceeds the size limit.")
    return InputFile(path, data)


@contextmanager
def staged_file(path: Path, data: bytes):
    with NamedTemporaryFile(dir=path.parent, prefix=".studio-save-", delete=False) as file:
        staged = Path(file.name)
        try:
            with suppress(FileNotFoundError):
                os.fchmod(file.fileno(), path.stat(follow_symlinks=False).st_mode & 0o777)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            yield staged
        finally:
            staged.unlink(missing_ok=True)


def managed_path(project_dir: Path, relative: str) -> Path:
    """Keep Studio-managed writes inside the project, without traversing aliases."""
    path = project_dir / relative
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise _unsafe_path() from exc
    if resolved != path or not resolved.is_relative_to(project_dir):
        raise _unsafe_path()
    return path


@dataclass(frozen=True)
class _Project:
    id: str
    document: YamlInput
    settings: ProjectSettings
    episode_dirs: dict[str, Path]

    @property
    def summary(self) -> ProjectSummary:
        return ProjectSummary(
            id=self.id, title=self.settings.title or self.document.file.path.parent.name,
            mode=self.settings.mode,
        )


class Workspace:
    def __init__(self, root: Path):
        self.root = root.expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise NotADirectoryError(self.root)

    def _checked_path(self, parent: Path, value: str) -> Path:
        try:
            path = (parent / Path(value).expanduser()).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise _unsafe_path() from exc
        if not path.is_relative_to(self.root):
            raise _unsafe_path()
        return path

    def _project_dirs(self):
        candidates = [self.root]
        candidates.extend(
            child for child in self.root.iterdir()
            if not child.name.startswith(".") and not child.is_symlink() and child.is_dir()
        )
        for directory in candidates:
            manifest = directory / MANIFEST_NAME
            if manifest.exists() or manifest.is_symlink():
                key = directory.relative_to(self.root).as_posix().encode("utf-8", errors="surrogateescape")
                yield sha256(key).hexdigest(), directory

    def project_dir(self, project_id: str) -> Path:
        for candidate, directory in self._project_dirs():
            if candidate == project_id:
                return directory
        raise StudioError(404, "project_not_found", "This project is absent from the workspace.")

    def _load(self, project_id: str, directory: Path) -> _Project:
        try:
            document = YamlInput.parse(read_input(managed_path(directory, MANIFEST_NAME)))
            settings = document.validate(ProjectSettings)
        except (ScriptError, FileNotFoundError) as exc:
            raise StudioError(422, "invalid_project", "The project manifest is missing or invalid.") from exc

        episode_dirs = {}
        for episode_id, relative_path in settings.episodes.items():
            episode_dir = self._checked_path(directory, relative_path)
            if episode_dir.exists() and not episode_dir.is_dir():
                raise StudioError(422, "invalid_project", "An episode location must be a directory.")
            for name in ("production.yaml", "source.md", "overrides", "output"):
                self._checked_path(episode_dir, name)
            episode_dirs[episode_id] = episode_dir
        for namespace in (settings.assets, *settings.episode_assets.values()):
            for asset in namespace.values():
                if asset.path is not None:
                    self._checked_path(directory, asset.path)
        if settings.release and settings.release.cover:
            self._checked_path(directory, settings.release.cover)
        self._checked_path(directory, ".audiobook")
        return _Project(project_id, document, settings, episode_dirs)

    def list_projects(self) -> ProjectList:
        projects = []
        issues = []
        for project_id, directory in self._project_dirs():
            try:
                projects.append(self._load(project_id, directory).summary)
            except StudioError as exc:
                issues.append(ProjectIssue(id=project_id, code=exc.detail.code, message=exc.detail.message))
            except OSError:
                issues.append(ProjectIssue(id=project_id, code="workspace_io", message="The project cannot be read."))
        projects.sort(key=lambda project: (project.title.casefold(), project.id))
        return ProjectList(projects=projects, issues=sorted(issues, key=lambda issue: issue.id))

    def _episode_document(self, episode_dir: Path) -> YamlInput | None:
        script = self._checked_path(episode_dir, "production.yaml")
        try:
            return YamlInput.parse(read_input(script))
        except FileNotFoundError:
            return None

    def _episode_title(self, project: _Project, episode_id: str) -> str:
        title = project.settings.episode_titles.get(episode_id)
        if title is None:
            try:
                document = self._episode_document(project.episode_dirs[episode_id])
            except ScriptError:
                return episode_id
            if document and isinstance(document.value, dict):
                title = document.value.get("title")
        return title if isinstance(title, str) and title.strip() else episode_id

    def _details(self, project: _Project) -> ProjectDetails:
        return ProjectDetails(
            **project.summary.model_dump(), revision=project.document.file.sha256,
            cast={
                key: CastMember(name=character.name, voice=character.voice)
                for key, character in project.settings.cast.items()
            },
            episodes=[
                EpisodeSummary(id=episode_id, title=self._episode_title(project, episode_id))
                for episode_id in project.settings.episodes
            ],
        )

    def get(self, project_id: str) -> ProjectDetails:
        return self._details(self._load(project_id, self.project_dir(project_id)))

    def media_directory(self, project_id: str) -> Path:
        directory = self.project_dir(project_id)
        self._load(project_id, directory)
        return managed_path(directory, ".audiobook/studio-uploads")

    def create(self, request: ProjectCreate) -> ProjectDetails:
        name = f"project-{uuid4().hex}"
        project_id = sha256(name.encode("utf-8")).hexdigest()
        directory = self.root / name
        with TemporaryDirectory(prefix=".studio-project-", dir=self.root) as temporary:
            staged = Path(temporary)
            values = {"schema_version": 1, "title": request.title, "mode": request.mode, "episodes": {},
                      "emotions": {"neutral": {}}}
            (staged / MANIFEST_NAME).write_bytes(_yaml_bytes(values))
            if not publish_directory(staged, directory):
                raise StudioError(409, "project_exists", "A project already occupies the selected location.")
        return self._details(self._load(project_id, directory))

    @contextmanager
    def locked_project(self, project_id: str):
        directory = self.project_dir(project_id)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield self._load(project_id, directory)
        finally:
            os.close(fd)

    @contextmanager
    def _editing(self, project_id: str, revision: str):
        with self.locked_project(project_id) as project:
            if project.document.file.sha256 != revision:
                raise _conflict()
            yield project

    def _save(self, project: _Project, values: dict) -> ProjectDetails:
        try:
            settings = ProjectSettings.model_validate(values)
        except ValidationError as exc:
            raise StudioError(422, "invalid_project", "The change would make the project manifest invalid.") from exc

        manifest = project.document.file.path
        data = _yaml_bytes(values)
        updated = _Project(project.id, YamlInput.parse(InputFile(manifest, data)), settings, project.episode_dirs)
        details = self._details(updated)
        with staged_file(manifest, data) as staged:
            if read_input(manifest).data != project.document.file.data:
                raise _conflict()
            staged.replace(manifest)
        return details

    def _check_cast_removals(self, project: _Project, removed: set[str]) -> None:
        if not removed:
            return
        for directory in project.episode_dirs.values():
            try:
                document = self._episode_document(directory)
                production = document.validate(Production) if document else None
            except ScriptError as exc:
                raise _field("cast_in_use", "Repair invalid scripts before removing cast members.", "cast") from exc
            if production:
                for scene in production.scenes:
                    for event in scene.events:
                        if isinstance(event, Performance) and event.character in removed:
                            raise _field("cast_in_use", "A production script still uses this cast member.",
                                         "cast", event.character)

    def update(self, project_id: str, request: ProjectUpdate) -> ProjectDetails:
        with self._editing(project_id, request.revision) as project:
            values = dict(project.document.value)
            if request.title is not None:
                values["title"] = request.title
            if request.mode is not None:
                values["mode"] = request.mode
            if request.cast is not None:
                self._check_cast_removals(project, project.settings.cast.keys() - request.cast.keys())
                old_cast = values.get("cast", {})
                values["cast"] = {
                    key: {**old_cast.get(key, {}), **member.model_dump()}
                    for key, member in request.cast.items()
                }
            return self._save(project, values)

    def add_episode(self, project_id: str, request: EpisodeAdd) -> ProjectDetails:
        with self._editing(project_id, request.revision) as project:
            if request.id in project.settings.episodes:
                raise StudioError(409, "episode_exists", "An episode with this ID already exists.")
            relative = f"episodes/{request.id}"
            directory = managed_path(project.document.file.path.parent, relative)
            directory.parent.mkdir(exist_ok=True)
            try:
                directory.mkdir()
            except FileExistsError as exc:
                raise StudioError(409, "episode_directory_exists", "The episode directory is already in use.") from exc
            try:
                values = dict(project.document.value)
                values["episodes"] = {**project.settings.episodes, request.id: relative}
                values["episode_titles"] = {**project.settings.episode_titles, request.id: request.title}
                project.episode_dirs[request.id] = directory
                return self._save(project, values)
            except Exception:
                with suppress(OSError):
                    directory.rmdir()
                raise

    def rename_episode(self, project_id: str, episode_id: str, request: EpisodeRename) -> ProjectDetails:
        with self._editing(project_id, request.revision) as project:
            if episode_id not in project.settings.episodes:
                raise StudioError(404, "episode_not_found", "This episode is absent from the project.")
            values = dict(project.document.value)
            values["episode_titles"] = {**project.settings.episode_titles, episode_id: request.title}
            return self._save(project, values)

    def reorder_episodes(self, project_id: str, request: EpisodeOrder) -> ProjectDetails:
        with self._editing(project_id, request.revision) as project:
            episodes = project.settings.episodes
            if set(request.episode_ids) != episodes.keys() or len(request.episode_ids) != len(episodes):
                raise _field("invalid_episode_order", "Include every episode ID exactly once.", "episode_ids")
            values = dict(project.document.value)
            values["episodes"] = {episode_id: episodes[episode_id] for episode_id in request.episode_ids}
            return self._save(project, values)
