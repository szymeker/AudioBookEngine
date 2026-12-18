"""Use the engine's local takes and mixer for Studio auditions."""

import json
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile
from uuid import uuid4

import numpy as np
import soundfile as sf
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from audiobook_engine.mixer import Clip, PreviewError, write_mix
from audiobook_engine.preview import schedule_episode
from audiobook_engine.sound_effects import resolve_sound_effects
from audiobook_engine.studio.contracts import AuditionRequest, CueTakes, StudioError, TakeCandidate, TakeChange
from audiobook_engine.studio.media import WAV_TYPE, media_path
from audiobook_engine.studio.scripts import EpisodeScripts
from audiobook_engine.studio.workspace import managed_path
from audiobook_engine.take_library import TakeError, TakeLibrary
from audiobook_engine.takes import TakeSession, resolve_plan


def state_path(root: Path, name: str) -> Path:
    path = managed_path(root, f".audiobook/{name}")
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise StudioError(422, "invalid_audio", "Expected a regular take library file.")
    except FileNotFoundError:
        pass
    return path


def check_state(root: Path) -> None:
    for name in ("state.sqlite3", "state.sqlite3-journal", "state.sqlite3-wal", "state.sqlite3-shm", "synthesis.lock"):
        state_path(root, name)
    managed_path(root, ".audiobook/takes")


class EpisodeAudio:
    def __init__(self, scripts: EpisodeScripts):
        self.scripts = scripts
        self.workspace = scripts.workspace

    @contextmanager
    def compilation(self, project_id: str, episode_id: str, revision: str):
        with self.workspace.locked_project(project_id) as project:
            compilation = self.scripts.compilation(project, episode_id, revision)
            check_state(compilation.project_root)
            for scene in compilation.plan["scenes"]:
                for event in scene["events"]:
                    if event["type"] in ("dialogue", "recording"):
                        self.workspace._checked_path(compilation.output_dir.parent, f"overrides/{event['id']}.wav")
            try:
                yield compilation
            except TakeError as exc:
                raise StudioError(409, "take_error", str(exc)) from exc

    def _describe(self, session: TakeSession, cue_id: str) -> CueTakes:
        result = session.resolve(cue_id)
        return CueTakes(
            candidates=[
                TakeCandidate(id=take.id, origin=take.origin, label=take.label, compatible=result.line.compatible(take))
                for take in session.candidates(cue_id)
            ],
            active_id=result.take.id if result.take else None,
            locked=result.state.approved_at is not None, issue=result.issue,
        )

    def takes(self, project_id: str, episode_id: str, cue_id: str, revision: str) -> CueTakes:
        with self.compilation(project_id, episode_id, revision) as compilation, TakeSession.open(compilation) as session:
            return self._describe(session, cue_id)

    def change(self, project_id: str, episode_id: str, cue_id: str, payload: TakeChange) -> CueTakes:
        with self.compilation(project_id, episode_id, payload.revision) as compilation, TakeSession.open(compilation) as session:
            if payload.action == "import":
                line = session.line(cue_id)
                recording = media_path(self.workspace, project_id, payload.media_id).read_bytes()
                checksum = sha256(recording).hexdigest()
                result = session.resolve(cue_id)
                take = next((
                    candidate for candidate in session.candidates(cue_id)
                    if candidate.label and candidate.sha256 == checksum and line.compatible(candidate)
                ), None)
                if take is None:
                    take = session.library.store(
                        line.episode, line.id, "override", line.recording_fingerprint, recording, label=payload.label,
                    )
                if result.take is None and not result.state.approved_at:
                    session.select(cue_id, take.id, prefer_selected=True)
            elif payload.action == "select":
                session.select(cue_id, payload.take_id, prefer_selected=True)
            elif payload.action == "lock":
                session.approve(cue_id)
            else:
                session.unlock(cue_id)
            return self._describe(session, cue_id)

    def take_file(self, project_id: str, take_id: int) -> FileResponse:
        root = self.workspace.project_dir(project_id)
        check_state(root)
        with TakeLibrary.open(root) as library:
            take = library.get(take_id)
            if take is None:
                raise StudioError(404, "take_not_found", "This take is absent from the project.")
            path = managed_path(root, take.path.as_posix())
            try:
                library.verify(take)
            except TakeError as exc:
                raise StudioError(422, "invalid_audio", str(exc)) from exc
        return FileResponse(path, media_type=WAV_TYPE)

    def audition(self, project_id: str, episode_id: str, payload: AuditionRequest) -> StreamingResponse:
        with self.compilation(project_id, episode_id, payload.revision) as compilation:
            resolve_plan(compilation)
            resolve_sound_effects(compilation)
            scene = next((
                item for item in compilation.plan["scenes"] if any(event["id"] == payload.cue_id for event in item["events"])
            ), None)
            if scene is None:
                raise StudioError(404, "cue_not_found", "This cue is absent from the episode.")
            if payload.take_id is not None:
                with TakeSession.open(compilation) as session:
                    line = session.line(payload.cue_id)
                    take = session.library.get(payload.take_id)
                    if take is None or not line.compatible(take):
                        raise TakeError("Choose a compatible take to audition in context.")
                    session.library.verify(take)
                    line.event["take"] = take.media()
            for item in compilation.plan["scenes"]:
                for event in item["events"]:
                    stored = event.get("take") or event.get("sound_effect")
                    if stored:
                        managed_path(compilation.project_root, stored["path"])
        try:
            timeline, clips = schedule_episode(compilation, allow_missing=True)
            return _scene_audio(scene["id"], timeline, clips)
        except (PreviewError, sf.SoundFileError, ValueError) as exc:
            raise StudioError(422, "audition_error", str(exc)) from exc


def _scene_audio(scene_id: str, timeline: dict, clips: list[Clip]) -> StreamingResponse:
    scene_start = 0
    events = []
    for event in timeline["events"]:
        if event["scene_id"] == scene_id:
            events.append(event)
        elif events:
            break
        else:
            scene_start = event.get("cursor_after_frame", scene_start)
    available = [event for event in events if "issue" not in event]
    issues = [f"{event['id']}: {event['issue']}" for event in events if "issue" in event]
    if not available:
        raise PreviewError("No audio to audition in this scene. " + " ".join(issues))

    first = min(scene_start, min(event["start_frame"] for event in available))
    last = max(max(event["cursor_after_frame"], event["end_frame"], event.get("tail_end_frame", 0)) for event in available)
    if last <= first or not any(clip.start < last and clip.rendered_end > first for clip in clips):
        raise PreviewError("Import or select audio before auditioning this scene.")
    rate = timeline["sample_rate"]
    ranges = [
        {"id": event["id"], "type": event["type"], "start": (event["start_frame"] - first) / rate,
         "end": (event["end_frame"] - first) / rate}
        for event in available if event["end_frame"] > event["start_frame"]
    ]

    wav = TemporaryFile()
    try:
        write_mix(wav, clips, timeline, frame_range=(first, last))
        wav.seek(0)
        block = max(1, (last - first + 719) // 720)
        with sf.SoundFile(wav) as audio:
            peaks = [round(float(np.max(np.abs(samples))), 4) for samples in audio.blocks(blocksize=block)]
        wav.seek(0)
        metadata = json.dumps({
            "duration": (last - first) / rate, "peaks": peaks, "ranges": ranges, "issues": issues,
        }).encode()
        boundary = uuid4().hex

        def parts():
            yield (f'--{boundary}\r\nContent-Disposition: form-data; name="timeline"\r\n\r\n').encode()
            yield metadata
            yield (f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="audition.wav"'
                   f'\r\nContent-Type: {WAV_TYPE}\r\n\r\n').encode()
            yield from iter(lambda: wav.read(65536), b"")
            yield f"\r\n--{boundary}--\r\n".encode()

        return StreamingResponse(
            parts(), media_type=f"multipart/form-data; boundary={boundary}", background=BackgroundTask(wav.close),
        )
    except BaseException:
        wav.close()
        raise
