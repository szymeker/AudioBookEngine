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
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput, markdown_source_name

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


@dataclass(frozen=True)
class ReferenceIssue:
    path: tuple[str | int, ...]
    message: str
    original_line: int | None = None
    first_path: tuple[str | int, ...] | None = None


def production_reference_issues(
    settings: ProjectSettings, script: Production, source: InputFile | None,
) -> list[ReferenceIssue]:
    source_lines = len(source.lines()) if source else 0
    issues = []

    def report(path, message, *, original_line=None, first_path=None):
        issues.append(ReferenceIssue(path, message, original_line, first_path))

    tracks = {**_BUILTIN_TRACKS, **script.tracks}
    environments = set(settings.environments) | settings.rooms.keys()
    assets = settings.assets_for_episode(script.episode)
    for track in script.tracks:
        if track in _BUILTIN_TRACKS or track.startswith("dialogue-"):
            report(("tracks", track), f"reserved track ID {track!r}")
    scene_ids: dict[str, tuple[str | int, ...]] = {}
    event_ids: dict[str, tuple[str | int, ...]] = {}
    for si, scene in enumerate(script.scenes):
        scene_path = ("scenes", si)
        scene_id = (*scene_path, "id")
        if scene.id in scene_ids:
            report(scene_id, f"duplicate scene ID {scene.id!r}", first_path=scene_ids[scene.id])
        scene_ids.setdefault(scene.id, scene_id)
        if scene.environment not in environments:
            report((*scene_path, "environment"), f"unknown environment {scene.environment!r}")

        for di, direction in enumerate(scene.directions):
            if direction.end_line > source_lines:
                report((*scene_path, "directions", di), "direction points outside the Markdown source")

        for ei, event in enumerate(scene.events):
            path = (*scene_path, "events", ei)
            event_id = (*path, "id")
            original_line = None
            if event.origin:
                if event.origin.end_line > source_lines:
                    report((*path, "origin"), "origin points outside the Markdown source")
                else:
                    original_line = event.origin.line
            if event.id in event_ids:
                report(event_id, f"duplicate event ID {event.id!r}", first_path=event_ids[event.id])

            if isinstance(event, ClipEvent):
                if event.mode == "overlay" and event.pause_after_ms:
                    report((*path, "pause_after_ms"), "pause_after_ms is only supported on sequential clips")
                if event.anchor:
                    if event.mode != "overlay":
                        report((*path, "anchor"), "anchor is only supported on overlay clips")
                    if event.anchor.event not in event_ids or event.anchor.event == event.id:
                        report((*path, "anchor"), f"anchor must reference an earlier event, got {event.anchor.event!r}")
            event_ids.setdefault(event.id, event_id)

            references = []
            if isinstance(event, Performance):
                references = [("character", event.character, settings.cast)]
                if isinstance(event, Dialogue):
                    references.append(("emotion", event.emotion, settings.emotions))
            elif isinstance(event, EnvironmentChange):
                references = [("environment", event.environment, environments)]
            elif isinstance(event, MediaEvent):
                references = [("asset", event.asset, assets)]
                asset = assets.get(event.asset)
                if asset and asset.sound_effect and event.type == "music":
                    report(event_id, "generated effects require an sfx or ambience cue")
                if event.track:
                    if event.track not in tracks:
                        report((*path, "track"), f"unknown track {event.track!r}")
                    elif event.type != "sfx" and tracks[event.track] != event.type:
                        report(
                            (*path, "track"), f"event {event.id!r} requires track role {event.type!r}, "
                            f"found {tracks[event.track]!r}",
                        )
                if event.loop and event.duration_ms is None:
                    report((*path, "loop"), "loop requires duration_ms")
            for field, value, registry in references:
                if value not in registry:
                    report((*path, field), f"event {event.id!r} has unknown {field} {value!r}",
                           original_line=original_line)
    return issues


def _check_references(
    settings: ProjectSettings, document: YamlInput, script: Production, source: InputFile | None,
    *, importing: bool = False,
) -> None:
    errors = []
    for issue in production_reference_issues(settings, script, source):
        location = document.location(*issue.path)
        if source and issue.original_line:
            original = f"{source.path}:{issue.original_line}:1"
            location = original if importing else f"{location} (originally {original})"
        elif source and importing and issue.path[-1] == "environment":
            location = str(source.path)
        message = issue.message
        if issue.first_path:
            message += f", first at {document.location(*issue.first_path)}"
        errors.append(f"{location}: {message}")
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
    if script.source_sha256:
        source = InputFile.read(workspace.episode_dir / markdown_source_name(script.source_sha256))
        if source.sha256 != script.source_sha256:
            raise ScriptError(f"{document.location('source_sha256')}: Markdown source hash does not match")
    else:
        source = InputFile.read(workspace.source) if workspace.source.exists() else None
    return compile_production(workspace.manifest, workspace.settings, document, script, source)


def compile_production(
    manifest: YamlInput, settings: ProjectSettings, document: YamlInput, script: Production,
    source: InputFile | None,
) -> Compilation:
    """Compile a snapshot of the authoring files already read by the caller."""
    project = Project(manifest.file.path, manifest.value)
    workspace = _Workspace(project, manifest, settings, document.file.path.parent)
    _check_references(settings, document, script, source)

    plan = script.model_dump(mode="json", exclude_none=True)
    plan["schema_version"] = _PLAN_VERSION
    plan["production_schema_version"] = script.schema_version
    inputs = [workspace.manifest.file, document.file]
    if source:
        inputs.append(source)
    plan["input_hashes"] = {workspace.relative(file.path): file.sha256 for file in inputs}
    plan["mode"] = script.mode or workspace.settings.mode
    plan["title"] = workspace.settings.episode_titles.get(script.episode, script.title)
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
    assets = settings.assets_for_episode(script.episode)
    episode_assets = settings.episode_assets.get(script.episode, {})
    episode_effects = set()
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
                asset = assets[event.asset]
                scoped = event.asset in episode_assets
                if asset.sound_effect:
                    plan.setdefault("sound_effects", {})[event.asset] = asset.sound_effect.model_dump(mode="json")
                    if scoped:
                        episode_effects.add(event.asset)
                else:
                    namespace = ("episode_assets", script.episode) if scoped else ("assets",)
                    location = manifest.location(*namespace, event.asset, "path")
                    asset_path = _resolve_path(workspace.project, asset.path, location)
                    planned["asset_path"] = workspace.relative(asset_path)
            elif isinstance(event, EnvironmentChange):
                environments.add(event.environment)
        if source:
            for direction in plan["scenes"][si]["directions"]:
                direction["path"] = workspace.relative(source.path)

    if episode_effects:
        plan["episode_sound_effects"] = sorted(episode_effects)
    rooms = {}
    for name, room in workspace.settings.rooms.items():
        if name in environments:
            asset = settings.assets.get(room.impulse_response)
            if asset is None or asset.path is None:
                location = manifest.location("rooms", name, "impulse_response")
                raise ScriptError(f"{location}: a room impulse response requires a local asset path")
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
    _check_references(workspace.settings, document, script, source, importing=True)
    with _stage(workspace.script, data) as staged:
        try:
            os.link(staged, workspace.script)
        except FileExistsError as exc:
            raise ScriptError(existing) from exc
    return workspace.script
