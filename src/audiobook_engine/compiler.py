"""Compile a versioned production plan without invoking media tools."""

import json
import os
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml
from pydantic import ValidationError

from audiobook_engine.markdown_import import map_markdown
from audiobook_engine.project import Project, find_project_manifest
from audiobook_engine.script import (
    ClipEvent, Dialogue, EnvironmentChange, MediaEvent, Performance, Production, ProjectSettings,
)
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput

_PLAN_VERSION = 1
_BUILTIN_TRACKS = {kind: kind for kind in ("effects", "signatures", "ambience", "music")}


@dataclass(frozen=True)
class _Workspace:
    project: Project
    manifest: YamlInput
    settings: ProjectSettings
    episode_dir: Path

    def relative(self, path: Path) -> str:
        return Path(os.path.relpath(path, self.project.root)).as_posix()

    @property
    def script(self) -> Path:
        return self.episode_dir / "production.yaml"

    @property
    def source(self) -> Path:
        return self.episode_dir / "source.md"


def _load_workspace(episode: str, selection: str | Path | None) -> _Workspace:
    path = find_project_manifest(selection)
    manifest = YamlInput.parse(InputFile.read(path))
    settings = manifest.validate(ProjectSettings)
    for name, room in settings.rooms.items():
        if room.impulse_response not in settings.assets:
            location = manifest.location("rooms", name, "impulse_response")
            raise ScriptError(f"{location}: unknown impulse response asset {room.impulse_response!r}")
        if settings.assets[room.impulse_response].path is None:
            location = manifest.location("rooms", name, "impulse_response")
            raise ScriptError(f"{location}: a room impulse response requires a local asset path")
    if episode not in settings.episodes:
        raise ScriptError(f"{manifest.location('episodes')}: unknown episode {episode!r}")
    project = Project(path, manifest.value)
    episode_dir = _resolve_path(project, settings.episodes[episode], manifest.location("episodes", episode))
    return _Workspace(project, manifest, settings, episode_dir)


def _resolve_path(project: Project, path: str, location: str) -> Path:
    try:
        return project.resolve_media_path(path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ScriptError(f"{location}: could not resolve {path!r}: {exc}") from exc


def _check_references(
    workspace: _Workspace,
    document: YamlInput,
    script: Production,
    source: InputFile | None,
    *,
    importing: bool = False,
) -> None:
    settings = workspace.settings
    source_lines = len(source.lines()) if source else 0
    errors = []
    tracks = {**_BUILTIN_TRACKS, **script.tracks}
    environments = set(settings.environments) | settings.rooms.keys()
    for track in script.tracks:
        if track in _BUILTIN_TRACKS or track.startswith("dialogue-"):
            errors.append(f"{document.location('tracks', track)}: reserved track ID {track!r}")
    scene_ids: dict[str, str] = {}
    event_ids: dict[str, str] = {}
    for si, scene in enumerate(script.scenes):
        scene_path = ("scenes", si)
        scene_at = document.location(*scene_path, "id")
        if scene.id in scene_ids:
            errors.append(f"{scene_at}: duplicate scene ID {scene.id!r}, first at {scene_ids[scene.id]}")
        scene_ids.setdefault(scene.id, scene_at)
        if scene.environment not in environments:
            location = document.location(*scene_path, "environment")
            if importing and source:
                location = str(source.path)
            errors.append(f"{location}: unknown environment {scene.environment!r}")

        for di, direction in enumerate(scene.directions):
            if direction.end_line > source_lines:
                location = document.location(*scene_path, "directions", di)
                errors.append(f"{location}: direction points outside {workspace.source}")

        for ei, event in enumerate(scene.events):
            path = (*scene_path, "events", ei)
            event_at = document.location(*path, "id")
            original_at = None
            if event.origin:
                if event.origin.end_line > source_lines:
                    errors.append(
                        f"{document.location(*path, 'origin')}: origin points outside {workspace.source}"
                    )
                else:
                    original_at = f"{workspace.source}:{event.origin.line}:1"
            if event.id in event_ids:
                errors.append(f"{event_at}: duplicate event ID {event.id!r}, first at {event_ids[event.id]}")

            if isinstance(event, ClipEvent):
                if event.mode == "overlay" and event.pause_after_ms:
                    location = document.location(*path, "pause_after_ms")
                    errors.append(f"{location}: pause_after_ms is only supported on sequential clips")
                if event.anchor:
                    location = document.location(*path, "anchor")
                    if event.mode != "overlay":
                        errors.append(f"{location}: anchor is only supported on overlay clips")
                    if event.anchor.event not in event_ids or event.anchor.event == event.id:
                        errors.append(f"{location}: anchor must reference an earlier event, got {event.anchor.event!r}")
            event_ids.setdefault(event.id, event_at)

            references = []
            if isinstance(event, Performance):
                references = [("character", event.character, settings.cast)]
                if isinstance(event, Dialogue):
                    references.append(("emotion", event.emotion, settings.emotions))
            elif isinstance(event, EnvironmentChange):
                references = [("environment", event.environment, environments)]
            elif isinstance(event, MediaEvent):
                references = [("asset", event.asset, settings.assets)]
                asset = settings.assets.get(event.asset)
                if asset and asset.sound_effect and event.type == "music":
                    errors.append(f"{event_at}: generated effects require an sfx or ambience cue")
                if event.track:
                    location = document.location(*path, "track")
                    if event.track not in tracks:
                        errors.append(f"{location}: unknown track {event.track!r}")
                    elif event.type != "sfx" and tracks[event.track] != event.type:
                        errors.append(
                            f"{location}: event {event.id!r} requires track role {event.type!r}, "
                            f"found {tracks[event.track]!r}"
                        )
                if event.loop and event.duration_ms is None:
                    errors.append(f"{document.location(*path, 'loop')}: loop requires duration_ms")
            for field, value, registry in references:
                if value not in registry:
                    location = document.location(*path, field)
                    if original_at:
                        location = original_at if importing else f"{location} (originally {original_at})"
                    errors.append(f"{location}: event {event.id!r} has unknown {field} {value!r}")

    if errors:
        raise ScriptError("\n".join(errors))


@dataclass(frozen=True)
class Compilation:
    """Compiled JSON data and the corresponding speaker-ordered reading copy."""

    project_root: Path
    output_dir: Path
    plan: dict
    reading_copy: str

    def write(self) -> tuple[Path, Path]:
        """Stage both outputs before publishing the plan and its reading copy."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        plan_path = self.output_dir / "plan.json"
        reading_path = self.output_dir / "reading-copy.txt"
        plan = json.dumps(self.plan, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        with ExitStack() as staged:
            plan_file = staged.enter_context(_stage(plan_path, plan.encode("utf-8")))
            reading_file = staged.enter_context(_stage(reading_path, self.reading_copy.encode("utf-8")))
            reading_file.replace(reading_path)
            plan_file.replace(plan_path)
        return plan_path, reading_path


@contextmanager
def _stage(destination: Path, contents: bytes):
    with NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.", delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(contents)
            file.close()
            yield staged
        finally:
            staged.unlink(missing_ok=True)


def compile_script(episode: str, project: str | Path | None = None) -> Compilation:
    """Compile authoring inputs and locate local overrides without opening the take library."""
    workspace = _load_workspace(episode, project)
    document = YamlInput.parse(InputFile.read(workspace.script))
    script = document.validate(Production)
    if script.episode != episode:
        raise ScriptError(
            f"{document.location('episode')}: expected episode {episode!r}, found {script.episode!r}"
        )
    source = InputFile.read(workspace.source) if workspace.source.exists() else None
    _check_references(workspace, document, script, source)

    plan = script.model_dump(mode="json", exclude_none=True)
    plan["schema_version"] = _PLAN_VERSION
    plan["production_schema_version"] = script.schema_version
    inputs = [workspace.manifest.file, document.file]
    if source:
        inputs.append(source)
    plan["input_hashes"] = {workspace.relative(file.path): file.sha256 for file in inputs}
    plan["mode"] = script.mode or workspace.settings.mode
    plan["title"] = workspace.settings.episode_titles.get(episode, script.title)
    if workspace.settings.synthesis:
        plan["synthesis"] = workspace.settings.synthesis.model_dump(mode="json")
    if workspace.settings.sound_effect_rates:
        plan["sound_effect_rates"] = {
            model: rate.model_dump(mode="json") for model, rate in workspace.settings.sound_effect_rates.items()
        }
    if workspace.settings.budget:
        plan["budget"] = workspace.settings.budget.model_dump(mode="json")
    if workspace.settings.release:
        plan["release"] = workspace.settings.release.model_dump(mode="json", exclude_none=True)

    spoken = []
    track_kinds = {**_BUILTIN_TRACKS, **script.tracks}
    active_tracks = {}
    environments = {scene.environment for scene in script.scenes}
    script_path = workspace.relative(document.file.path)
    for si, scene in enumerate(script.scenes):
        for ei, event in enumerate(scene.events):
            planned = plan["scenes"][si]["events"][ei]
            line, column = document.position(("scenes", si, "events", ei))
            planned["source"] = {"path": script_path, "line": line, "column": column}
            if event.origin and source:
                planned["origin"]["path"] = workspace.relative(source.path)
            if isinstance(event, Performance):
                character = workspace.settings.cast[event.character]
                planned["resolved_character"] = character.model_dump(exclude_none=True)
                if isinstance(event, Dialogue):
                    emotion = workspace.settings.emotions[event.emotion]
                    planned["resolved_emotion"] = emotion.model_dump(exclude_none=True)
                    text = event.text
                else:
                    text = event.transcript
                planned["track"] = f"dialogue-{event.character}"
                active_tracks[planned["track"]] = "dialogue"
                spoken.append(f"{character.name}: {text}")
                override = workspace.episode_dir / "overrides" / f"{event.id}.wav"
                if override.is_file():
                    planned["override_path"] = workspace.relative(override)
            elif isinstance(event, MediaEvent):
                planned["track"] = event.track or ("effects" if event.type == "sfx" else event.type)
                active_tracks[planned["track"]] = track_kinds[planned["track"]]
                asset = workspace.settings.assets[event.asset]
                if asset.sound_effect:
                    plan.setdefault("sound_effects", {})[event.asset] = asset.sound_effect.model_dump(mode="json")
                else:
                    location = workspace.manifest.location("assets", event.asset, "path")
                    asset_path = _resolve_path(workspace.project, asset.path, location)
                    planned["asset_path"] = workspace.relative(asset_path)
            elif isinstance(event, EnvironmentChange):
                environments.add(event.environment)
        if source:
            for direction in plan["scenes"][si]["directions"]:
                direction["path"] = workspace.relative(source.path)

    rooms = {}
    for name, room in workspace.settings.rooms.items():
        if name in environments:
            asset = workspace.settings.assets[room.impulse_response]
            location = workspace.manifest.location("assets", room.impulse_response, "path")
            path = _resolve_path(workspace.project, asset.path, location)
            rooms[name] = {**room.model_dump(), "impulse_response_path": workspace.relative(path)}
    if rooms:
        plan["rooms"] = rooms
    plan["tracks"] = active_tracks
    reading_copy = "\n\n".join(spoken) + ("\n" if spoken else "")
    plan["reading_copy_sha256"] = sha256(reading_copy.encode("utf-8")).hexdigest()
    return Compilation(workspace.project.root, workspace.episode_dir / "output", plan, reading_copy)


def compile_episode(episode: str, project: str | Path | None = None) -> Compilation:
    """Compile and annotate the plan with the current local take resolution."""
    from audiobook_engine.sound_effects import resolve_sound_effects
    from audiobook_engine.takes import resolve_plan

    compilation = compile_script(episode, project)
    resolve_plan(compilation)
    resolve_sound_effects(compilation)
    return compilation


def import_episode_markdown(
    episode: str,
    title: str,
    project: str | Path | None = None,
    *,
    language: str = "pl",
    scene_id: str = "main",
    environment: str = "studio",
    start_line: int = 1,
    end_line: int | None = None,
) -> Path:
    """Map source.md once and persist fresh IDs in a new production.yaml."""
    workspace = _load_workspace(episode, project)
    existing = f"{workspace.script}: production already exists. Edit the YAML to preserve its event IDs."
    if workspace.script.exists():
        raise ScriptError(existing)
    source = InputFile.read(workspace.source)
    try:
        scene = map_markdown(
            source,
            workspace.settings.cast,
            scene_id=scene_id,
            environment=environment,
            start_line=start_line,
            end_line=end_line,
        )
        script = Production(
            schema_version=1, episode=episode, title=title, language=language, scenes=[scene]
        )
    except ValidationError as exc:
        raise ScriptError(f"{source.path}:{start_line}:1: {exc}") from exc

    data = yaml.safe_dump(
        script.model_dump(mode="json", exclude_defaults=True, exclude_none=True),
        allow_unicode=True,
        sort_keys=False,
    ).encode("utf-8")
    document = YamlInput.parse(InputFile(workspace.script, data))
    _check_references(workspace, document, script, source, importing=True)
    with _stage(workspace.script, data) as staged:
        try:
            os.link(staged, workspace.script)
        except FileExistsError as exc:
            raise ScriptError(existing) from exc
    return workspace.script
