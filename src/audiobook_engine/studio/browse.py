"""Browse the project's saved scripts and local audio without calling a provider."""

import stat
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryFile

import soundfile as sf
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from audiobook_engine.script import Asset, Dialogue, MediaEvent, Performance
from audiobook_engine.studio.audio import EpisodeAudio, check_state, state_path
from audiobook_engine.studio.contracts import (
    AssetBrowser, AssetUse, AssetVersion, BrowseTake, CastBrowser, CastLine, EpisodeAssets, EpisodeSummary, ProjectAsset,
    ProjectCastMember, RegisterProjectAsset, StudioError,
)
from audiobook_engine.studio.media import WAV_TYPE, register_local_asset
from audiobook_engine.studio.scripts import _Snapshot
from audiobook_engine.studio.workspace import _Project
from audiobook_engine.synthesis import SynthesisRequest
from audiobook_engine.take_library import TakeLibrary
from audiobook_engine.takes import TakeSession


_AUDIO_TYPES = {
    "WAV": WAV_TYPE, "WAVEX": WAV_TYPE, "FLAC": "audio/flac", "OGG": "audio/ogg", "MP3": "audio/mpeg",
}


class ProjectBrowser:
    def __init__(self, audio: EpisodeAudio):
        self.audio = audio
        self.scripts = audio.scripts
        self.workspace = audio.workspace

    def _episodes(self, project: _Project):
        for episode_id in project.episode_dirs:
            snapshot = self.scripts._snapshot(project, episode_id)
            script_title = snapshot.production.title if snapshot.production else episode_id
            yield EpisodeSummary(id=episode_id, title=project.settings.episode_titles.get(episode_id, script_title)), snapshot

    def _asset_path(self, project: _Project, asset: Asset | None) -> Path | None:
        if asset is None or asset.path is None:
            return None
        path = self.workspace._checked_path(project.document.file.path.parent, asset.path)
        try:
            if stat.S_ISREG(path.stat().st_mode):
                return path
        except FileNotFoundError:
            pass
        return None

    def assets(self, project_id: str) -> AssetBrowser:
        project = self.scripts._open(project_id)
        root = project.document.file.path.parent
        check_state(root)
        effects = ()
        if state_path(root, "state.sqlite3").is_file():
            with TakeLibrary.open(root) as library:
                effects = library.sound_effects()

        settings = project.settings
        by_scope = defaultdict(list)
        by_fingerprint = defaultdict(list)
        for take in effects:
            name = take.line_id.removeprefix("sfx:")
            scope, separator, asset_id = name.partition(":")
            episode_id = None
            if separator and scope in project.episode_dirs:
                episode_id, name = scope, asset_id
            elif name not in settings.assets and name in settings.episode_assets.get(take.episode, {}):
                # Older takes used bare asset IDs, including for assets since moved to an episode.
                episode_id = take.episode
            by_scope[episode_id, name].append(take)
            by_fingerprint[take.fingerprint].append(take)

        inventory: dict[str | None, dict[str, ProjectAsset]] = {None: {}}
        for episode_id in project.episode_dirs:
            inventory[episode_id] = {}
        for episode_id, namespace in [(None, settings.assets), *settings.episode_assets.items()]:
            for name, spec in namespace.items():
                effect = spec.sound_effect
                versions = {take.id: False for take in by_scope.pop((episode_id, name), [])}
                if effect:
                    fingerprint = SynthesisRequest.for_effect(effect).fingerprint
                    versions.update((take.id, True) for take in by_fingerprint.get(fingerprint, []))
                inventory[episode_id][name] = ProjectAsset(
                    id=name, file_name=Path(spec.path).name if spec.path else None,
                    local_audio=self._asset_path(project, spec) is not None,
                    prompt=effect.text if effect else None,
                    versions=[AssetVersion(id=take_id, current=current) for take_id, current in sorted(versions.items())],
                )
        for (episode_id, name), takes in by_scope.items():
            inventory[episode_id][name] = ProjectAsset(
                id=name, versions=[AssetVersion(id=take.id, current=False) for take in takes],
            )
        general = inventory[None]
        for name, room in settings.rooms.items():
            if room.impulse_response in general:
                general[room.impulse_response].rooms.append(name)

        issues = []
        groups = []
        for episode, snapshot in self._episodes(project):
            local = inventory[episode.id]
            if snapshot.issues:
                issues.append(episode)
            if snapshot.production:
                episode_assets = settings.episode_assets.get(episode.id, {})
                for scene in snapshot.production.scenes:
                    for cue in scene.events:
                        if not isinstance(cue, MediaEvent):
                            continue
                        asset = (local if cue.asset in episode_assets else general).get(cue.asset)
                        if asset:
                            asset.uses.append(AssetUse(
                                episode=episode, scene_id=scene.id, cue_id=cue.id, kind=cue.type,
                            ))
            groups.append(EpisodeAssets(episode=episode, assets=list(local.values())))
        return AssetBrowser(
            **project.summary.model_dump(), assets=list(general.values()), episode_assets=groups, script_issues=issues,
        )

    def add_asset(self, project_id: str, request: RegisterProjectAsset) -> ProjectAsset:
        with self.workspace.locked_project(project_id) as project:
            path = register_local_asset(self.workspace, project, request.name, request.media_id, request.episode_id)
        return ProjectAsset(id=request.name, file_name=path.name, local_audio=True)

    def _take_session(self, project: _Project, snapshot: _Snapshot, library: TakeLibrary) -> TakeSession:
        compilation = self.scripts._compile_snapshot(project, snapshot)
        self.audio.check_overrides(compilation)
        return TakeSession(compilation, library)

    def cast(self, project_id: str) -> CastBrowser:
        with self.workspace.locked_project(project_id) as project:
            root = project.document.file.path.parent
            check_state(root)
            cast = {
                name: ProjectCastMember(id=name, name=member.name, voice=member.voice)
                for name, member in project.settings.cast.items()
            }
            issues = []
            with TakeLibrary.open(root) as library:
                for episode, snapshot in self._episodes(project):
                    if not snapshot.production:
                        if snapshot.issues:
                            issues.append(episode)
                        continue
                    try:
                        session = self._take_session(project, snapshot, library)
                    except StudioError:
                        issues.append(episode)
                        session = None

                    for scene in snapshot.production.scenes:
                        for cue in scene.events:
                            if not isinstance(cue, Performance) or cue.character not in cast:
                                continue
                            line = CastLine(
                                episode=episode, scene_id=scene.id, cue_id=cue.id, kind=cue.type,
                                text=cue.text if isinstance(cue, Dialogue) else cue.transcript,
                                emotion=cue.emotion if isinstance(cue, Dialogue) else None,
                            )
                            if session:
                                audio = self.audio.describe(session, cue.id)
                                line.takes = audio.candidates
                                line.active_id = audio.active_id
                                line.locked = audio.locked
                            else:
                                state = library.state(episode.id, cue.id)
                                line.takes = [
                                    BrowseTake(id=take.id, origin=take.origin, label=take.label, compatible=None)
                                    for take in library.candidates(episode.id, cue.id, None, state.selected_id)
                                ]
                            cast[cue.character].lines.append(line)
        return CastBrowser(**project.summary.model_dump(), cast=list(cast.values()), script_issues=issues)

    def asset_file(self, project_id: str, asset_id: str, episode_id: str | None) -> FileResponse | StreamingResponse:
        project = self.scripts._open(project_id)
        assets = project.settings.assets if episode_id is None else project.settings.episode_assets.get(episode_id, {})
        path = self._asset_path(project, assets.get(asset_id))
        if path is None:
            raise StudioError(404, "asset_not_found", "This asset has no local audio file.")
        try:
            with sf.SoundFile(path) as source:
                if media_type := _AUDIO_TYPES.get(source.format):
                    return FileResponse(path, media_type=media_type)
                # The engine also accepts formats that browsers cannot play directly.
                wav = TemporaryFile()
                try:
                    with sf.SoundFile(
                        wav, "w", samplerate=source.samplerate, channels=source.channels,
                        format="WAV", subtype="PCM_24",
                    ) as output:
                        for block in source.blocks(blocksize=65536, dtype="float32"):
                            output.write(block)
                    wav.seek(0)
                    return StreamingResponse(
                        iter(lambda: wav.read(65536), b""), media_type=WAV_TYPE, background=BackgroundTask(wav.close),
                    )
                except BaseException:
                    wav.close()
                    raise
        except (ValueError, sf.SoundFileError) as exc:
            raise StudioError(422, "invalid_audio", "Could not read the asset as audio.") from exc
