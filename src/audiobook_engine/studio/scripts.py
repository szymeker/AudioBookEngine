"""Read, import and publish the CLI's production scripts from Studio."""

import os
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import yaml
from pydantic import ValidationError

from audiobook_engine.compiler import Compilation, compile_production, production_reference_issues
from audiobook_engine.markdown_import import map_markdown
from audiobook_engine.script import MediaEvent, Production
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput, markdown_source_name, validation_path
from audiobook_engine.studio.contracts import (
    EpisodeScript, FieldIssue, ImportedScript, RegisterAsset, ScriptImport, ScriptOptions, ScriptSave, StudioError,
)
from audiobook_engine.studio.media import asset_audio_options, register_local_asset
from audiobook_engine.studio.workspace import MAX_YAML_BYTES, Workspace, _Project, managed_path, read_input, staged_file


def _read_optional(path: Path) -> InputFile | None:
    try:
        return read_input(path)
    except FileNotFoundError:
        return None


def _conflict() -> StudioError:
    return StudioError(409, "revision_conflict", "The script or its project settings changed on disk.")


def _issue(
    path: tuple[str | int, ...], message: str, *, line: int | None = None, code: str = "invalid_script",
) -> FieldIssue:
    return FieldIssue(path=["body", "production", *path], code=code, message=message, line=line)


def _parse(file: InputFile) -> YamlInput:
    try:
        return YamlInput.parse(file)
    except ScriptError as exc:
        mark = getattr(exc.__cause__, "problem_mark", None)
        message = getattr(exc.__cause__, "problem", None) or "Could not read the production YAML."
        field = _issue((), message, line=mark.line + 1 if mark else None)
        raise StudioError(422, "invalid_yaml", "Check the production YAML.", field) from exc


def _validate(values, document: YamlInput | None = None) -> Production:
    try:
        return Production.model_validate(values)
    except ValidationError as exc:
        issues = []
        for error in exc.errors(include_url=False, include_input=False):
            path = validation_path(error)
            issues.append(_issue(path, error["msg"], line=document.position(path)[0] if document else None,
                                 code=error["type"]))
        raise StudioError(422, "invalid_script", "Check the highlighted script fields.", *issues) from exc


def _import_bytes(content: str) -> bytes:
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise StudioError(422, "invalid_text", "Import text must use UTF-8.") from exc
    if len(data) > MAX_YAML_BYTES:
        raise StudioError(422, "script_too_large", "Script source must be 2 MiB or smaller.")
    return data


def _dump(production: Production) -> dict:
    return production.model_dump(mode="json", exclude_unset=True)


def _revision(project: _Project, script: InputFile | None, source: InputFile | None) -> str:
    parts = (project.document.file.sha256, script.sha256 if script else "", source.sha256 if source else "")
    return sha256(":".join(parts).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class _Snapshot:
    path: Path
    script: InputFile | None
    source: InputFile | None
    production: Production | None
    revision: str
    issues: list[FieldIssue]
    document: YamlInput | None


class EpisodeScripts:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def _open(self, project_id: str) -> _Project:
        return self.workspace._load(project_id, self.workspace.project_dir(project_id))

    def _path(self, project: _Project, episode_id: str) -> Path:
        directory = project.episode_dirs.get(episode_id)
        if directory is None:
            raise StudioError(404, "episode_not_found", "This episode is absent from the project.")
        return managed_path(directory, "production.yaml")

    def _options(self, project: _Project, episode_id: str) -> ScriptOptions:
        settings = project.settings
        assets = settings.assets_for_episode(episode_id)
        wavs, durations = asset_audio_options(self.workspace, project.document.file.path.parent, assets)
        return ScriptOptions(
            speakers={key: character.name for key, character in settings.cast.items()},
            emotions=list(settings.emotions),
            environments=list(dict.fromkeys([*settings.environments, *settings.rooms])),
            assets=list(assets),
            asset_wavs=wavs, asset_durations_ms=durations,
            sound_effects=[name for name, asset in assets.items() if asset.sound_effect],
        )

    def _blank(self, project: _Project, episode_id: str) -> dict:
        return {
            "schema_version": 1, "episode": episode_id, "title": project.settings.episode_titles.get(episode_id, episode_id),
            "language": "pl", "scenes": [],
        }

    def _source(self, directory: Path, digest: str | None) -> InputFile | None:
        return _read_optional(managed_path(directory, markdown_source_name(digest) if digest else "source.md"))

    def _reference_fields(
        self, project: _Project, production: Production, source: InputFile | None,
        document: YamlInput | None = None, *, markdown: bool = False,
    ) -> list[FieldIssue]:
        if production.source_sha256 and (source is None or source.sha256 != production.source_sha256):
            return [_issue(("source_sha256",), "The matching Markdown source is missing or has changed.")]
        try:
            references = production_reference_issues(project.settings, production, source)
        except ScriptError:
            return [_issue(("source_sha256",), "The Markdown source must use UTF-8.")]
        issues = []
        for issue in references:
            line = document.position(issue.path)[0] if document else None
            if markdown and len(issue.path) >= 5 and issue.path[2] == "events":
                origin = production.scenes[issue.path[1]].events[issue.path[3]].origin
                line = origin.line if origin else None
            issues.append(_issue(issue.path, issue.message, line=line))
        return issues

    def _snapshot(self, project: _Project, episode_id: str) -> _Snapshot:
        path = self._path(project, episode_id)
        file = _read_optional(path)
        document = production = None
        issues = []
        if file:
            try:
                document = _parse(file)
                production = _validate(document.value, document)
            except StudioError as exc:
                issues = exc.detail.fields
        source = self._source(path.parent, production.source_sha256 if production else None)
        if production:
            if production.episode != episode_id:
                issues.append(_issue(("episode",), f"Expected episode {episode_id!r}, found {production.episode!r}."))
            issues.extend(self._reference_fields(project, production, source, document))
        return _Snapshot(path, file, source, production, _revision(project, file, source), issues, document)

    def get(self, project_id: str, episode_id: str) -> EpisodeScript:
        return self._response(self._open(project_id), episode_id)

    def _response(self, project: _Project, episode_id: str) -> EpisodeScript:
        state = self._snapshot(project, episode_id)
        title = project.settings.episode_titles.get(episode_id, state.production.title if state.production else episode_id)
        draft = _dump(state.production) if state.production else None
        if not state.script:
            draft = self._blank(project, episode_id)
        return EpisodeScript(
            revision=state.revision, title=title, production=draft,
            mode=(state.production.mode if state.production else None) or project.settings.mode,
            yaml=state.script.data.decode("utf-8-sig", errors="replace") if state.script else None,
            options=self._options(project, episode_id), issues=state.issues,
        )

    def compilation(self, project: _Project, episode_id: str, revision: str | None) -> Compilation:
        state = self._snapshot(project, episode_id)
        if revision is not None and state.revision != revision:
            raise _conflict()
        return self._compile_snapshot(project, state)

    def _compile_snapshot(self, project: _Project, state: _Snapshot) -> Compilation:
        if state.production is None or state.document is None or state.issues:
            raise StudioError(422, "invalid_script", "Save a valid script before working with audio.", *state.issues)
        try:
            return compile_production(project.document, project.settings, state.document, state.production, state.source)
        except ScriptError as exc:
            raise StudioError(422, "invalid_script", str(exc)) from exc

    def register_asset(self, project_id: str, episode_id: str, request: RegisterAsset) -> EpisodeScript:
        with self.workspace.locked_project(project_id) as project:
            if self._snapshot(project, episode_id).revision != request.revision:
                raise _conflict()
            register_local_asset(self.workspace, project, request.name, request.media_id, episode_id)
            return self.get(project_id, episode_id)

    def import_script(self, project_id: str, episode_id: str, request: ScriptImport) -> ImportedScript:
        project = self._open(project_id)
        path = self._path(project, episode_id)
        data = _import_bytes(request.text)
        if request.format == "yaml":
            document = _parse(InputFile(path, data))
            production = _validate(document.value, document)
            # The editor always saves to the episode selected in the library.
            production.episode = episode_id
            source = self._source(path.parent, production.source_sha256)
            if request.markdown is not None:
                source = InputFile(Path("Markdown"), _import_bytes(request.markdown))
                if production.source_sha256 and source.sha256 != production.source_sha256:
                    field = _issue(("source_sha256",), "This Markdown file differs from the source named in the YAML.")
                    raise StudioError(422, "invalid_markdown", "Choose the matching Markdown source.", field)
                production.source_sha256 = source.sha256
            if source is None and (production.source_sha256 or any(
                scene.directions or any(event.origin for event in scene.events) for scene in production.scenes
            )):
                field = _issue(("source_sha256",), "Choose the matching Markdown source file for this YAML.")
                raise StudioError(422, "missing_markdown", "This YAML references a Markdown source.", field)
            issues = self._reference_fields(project, production, source, document)
        else:
            source = InputFile(Path("Markdown"), data)
            environments = self._options(project, episode_id).environments
            environment = "studio" if "studio" in environments else next(iter(environments), "studio")
            try:
                scene = map_markdown(source, project.settings.cast, scene_id="main", environment=environment)
            except ScriptError as exc:
                issues = []
                for diagnostic in str(exc).splitlines():
                    match = re.fullmatch(r"Markdown:(\d+):\d+: (.*)", diagnostic)
                    issues.append(_issue((), match[2] if match else diagnostic, line=int(match[1]) if match else None))
                raise StudioError(422, "invalid_markdown", "Check the highlighted Markdown lines.", *issues) from exc
            draft = self._blank(project, episode_id)
            draft.update(scenes=[scene.model_dump(mode="json", exclude_defaults=True)], source_sha256=source.sha256)
            production = _validate(draft)
            issues = self._reference_fields(project, production, source, markdown=True)
        return ImportedScript(production=_dump(production), issues=issues)

    def save(self, project_id: str, episode_id: str, request: ScriptSave) -> EpisodeScript:
        with self.workspace.locked_project(project_id) as project:
            state = self._snapshot(project, episode_id)
            if state.revision != request.revision:
                raise _conflict()
            production = _validate(request.production)
            if production.episode != episode_id:
                field = _issue(("episode",), f"Expected episode {episode_id!r}.")
                raise StudioError(422, "invalid_script", "Check the episode ID.", field)
            source = self._source(state.path.parent, production.source_sha256)
            new_source = None
            if request.markdown is not None:
                data = _import_bytes(request.markdown)
                digest = sha256(data).hexdigest()
                if digest != production.source_sha256:
                    raise StudioError(422, "invalid_markdown", "The Markdown does not match the imported draft.")
                new_source = source = InputFile(managed_path(state.path.parent, markdown_source_name(digest)), data)
            issues = self._reference_fields(project, production, source)
            if issues:
                raise StudioError(422, "invalid_script", "Check the highlighted script fields.", *issues)
            assets = project.settings.assets_for_episode(episode_id)
            for scene in production.scenes:
                for cue in scene.events:
                    if isinstance(cue, MediaEvent) and cue.description is None:
                        effect = assets[cue.asset].sound_effect
                        if effect:
                            cue.description = effect.text
            try:
                data = _import_bytes(yaml.safe_dump(_dump(production), allow_unicode=True, sort_keys=False))
            except RecursionError as exc:
                raise StudioError(422, "invalid_script", "The script data is nested too deeply.") from exc

            state.path.parent.mkdir(parents=True, exist_ok=True)
            with staged_file(state.path, data) as staged:
                # The immutable source must be available before publishing its reference.
                prior_source = state.source
                if new_source:
                    self._publish_source(new_source)
                    if not prior_source and state.production and state.production.source_sha256 == new_source.sha256:
                        prior_source = new_source
                if source != self._source(state.path.parent, production.source_sha256):
                    raise _conflict()
                latest = self._snapshot(self._open(project_id), episode_id)
                if latest.path != state.path or latest.revision != _revision(project, state.script, prior_source):
                    raise _conflict()
                if state.script is None:
                    try:
                        os.link(staged, state.path)
                    except FileExistsError as exc:
                        raise _conflict() from exc
                else:
                    staged.replace(state.path)
            return self._response(project, episode_id)

    def _publish_source(self, source: InputFile) -> None:
        source.path.parent.mkdir(exist_ok=True)
        with staged_file(source.path, source.data) as staged:
            try:
                os.link(staged, source.path)
            except FileExistsError:
                if _read_optional(source.path) != source:
                    raise _conflict()
