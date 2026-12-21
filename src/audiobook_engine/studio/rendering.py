"""Run offline Studio renders and share verified releases with the CLI."""

import fcntl
import json
import logging
import shutil
import stat
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import BinaryIO
from uuid import uuid4

import soundfile as sf
from fastapi import BackgroundTasks
from fastapi.responses import FileResponse

from audiobook_engine.build import BuildError, stage_build
from audiobook_engine.compiler import Compilation
from audiobook_engine.mixer import PreviewError, write_mix
from audiobook_engine.output import publish_directory
from audiobook_engine.preview import scene_range, schedule_episode, write_timeline
from audiobook_engine.release import (
    approval_path, approve_compilation, publish_release, read_candidate, release_inputs, stage_release_candidate,
    verify_release_files,
)
from audiobook_engine.sound_effects import resolve_sound_effects
from audiobook_engine.studio.audio import EpisodeAudio
from audiobook_engine.studio.contracts import MixApproval, RenderRequest, RenderStatus, StudioError
from audiobook_engine.studio.job_store import RenderJob, RenderJobs
from audiobook_engine.studio.media import check_state, state_path
from audiobook_engine.studio.workspace import managed_path
from audiobook_engine.synthesis import canonical_json, fingerprint
from audiobook_engine.take_library import TakeError, TakeLibrary
from audiobook_engine.takes import resolve_plan

logger = logging.getLogger(__name__)
ACTIVE = {"queued", "running", "cancelling"}
_FRAME_FIELDS = {"start_frame", "end_frame", "cursor_after_frame", "tail_end_frame"}


class _Cancelled(Exception):
    pass


def _try_lock(root: Path, name: str = "studio-render.lock") -> BinaryIO | None:
    handle = state_path(root, name).open("a+b")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    except OSError:
        handle.close()
        raise
    return handle


def _recover(jobs: RenderJobs, job: RenderJob) -> None:
    if job.status == "cancelling":
        jobs.update(job.id, "cancelled", "Cancelled")
    else:
        jobs.update(job.id, "failed", "Interrupted", "The Studio stopped during rendering. Start a new render to retry.")


def _get(jobs: RenderJobs, episode: str, job_id: str) -> RenderJob:
    job = jobs.get(episode, job_id)
    if job is None:
        raise StudioError(404, "render_not_found", "This render is absent from the episode.")
    return job


def _status(job: RenderJob, **state) -> RenderStatus:
    return RenderStatus(
        id=job.id, kind=job.kind, scene_id=job.scene_id, status=job.status, phase=job.phase,
        message=job.message, **job.result, **state,
    )


def _output(directory: Path, relative: str = "output") -> Path:
    return managed_path(directory, relative)


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _read_record(path: Path) -> dict:
    if not _regular(path):
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError, FileNotFoundError):
        return {}
    return data if isinstance(data, dict) else {}


def _artifact_dir(output: Path, job: RenderJob, *, exported: bool = False) -> Path:
    if build_id := job.result.get("build_id"):
        directory = build_id if exported else f"review/{build_id}"
    else:
        directory = f".studio-renders/{job.id}"
    return managed_path(output, directory)


def _check_artifacts(directory: Path, files: list[str], *, required: bool = True) -> None:
    for name in files:
        path = managed_path(directory, name)
        if required and not _regular(path):
            raise BuildError(f"Release artifact {name} is missing or has changed.")
        if path.exists() and not _regular(path):
            raise BuildError(f"Expected a regular file for release artifact {name}.")


class StudioRendering:
    def __init__(self, audio: EpisodeAudio):
        self.audio = audio
        self.workspace = audio.workspace

    def _snapshot(self, compilation: Compilation) -> tuple[str, dict[str, str | None]]:
        root = compilation.project_root
        _output(compilation.output_dir.parent)
        resolve_plan(compilation)
        resolve_sound_effects(compilation)
        plan = compilation.plan
        hashes = {}

        def add_media(relative: str) -> None:
            if relative in hashes:
                return
            path = self.workspace._checked_path(root, relative)
            if path.is_file():
                with path.open("rb") as media:
                    hashes[relative] = file_digest(media, "sha256").hexdigest()
            else:
                hashes[relative] = None

        for scene in plan["scenes"]:
            for event in scene["events"]:
                if stored := event.get("take") or event.get("sound_effect"):
                    managed_path(root, stored["path"])
                    hashes[stored["path"]] = stored["sha256"]
                elif asset := event.get("asset_path"):
                    add_media(asset)
        for room in plan.get("rooms", {}).values():
            add_media(room["impulse_response_path"])
        if cover := plan.get("release", {}).get("cover"):
            add_media(cover)
        # Resolution can report a change once and then go quiet. Bind the input bytes
        # and the resolved performances, independently of diagnostics and take locks.
        takes = {
            event["id"]: {key: value for key, value in event["take"].items() if key != "approved_at"}
            for scene in plan["scenes"] for event in scene["events"] if "take" in event
        }
        signature = fingerprint(canonical_json({
            "inputs": plan["input_hashes"], "schema": plan["schema_version"], "takes": takes, "media": hashes,
        }))
        return signature, hashes

    def start(
        self, project_id: str, episode: str, request: RenderRequest, background: BackgroundTasks,
    ) -> RenderStatus:
        with self.audio.compilation(project_id, episode, request.revision) as compilation:
            if request.scene_id and not any(scene["id"] == request.scene_id for scene in compilation.plan["scenes"]):
                raise StudioError(404, "scene_not_found", "This scene is absent from the saved script.")
            signature, hashes = self._snapshot(compilation)
            root = compilation.project_root
            lock = _try_lock(root)
            try:
                with TakeLibrary.open(root) as library:
                    jobs = library.render_jobs
                    active = jobs.active()
                    if lock is None:
                        if active and (active.episode, active.snapshot, active.kind, active.scene_id) == (
                            episode, signature, request.kind, request.scene_id,
                        ):
                            return _status(active)
                        raise StudioError(409, "render_busy", "Another render is running in this project.")
                    if active:
                        _recover(jobs, active)
                    for job in jobs.list(episode):
                        if (job.snapshot, job.kind, job.scene_id, job.status) == (
                            signature, request.kind, request.scene_id, "completed",
                        ) and self._available(compilation.output_dir, job):
                            lock.close()
                            return _status(job)
                    job = jobs.add(uuid4().hex, episode, signature, request.kind, request.scene_id)
                background.add_task(self._run, job, compilation, hashes, lock)
                return _status(job)
            except BaseException:
                if lock is not None:
                    lock.close()
                raise

    def _available(self, output: Path, job: RenderJob) -> bool:
        directory = _artifact_dir(output, job)
        return all(_regular(managed_path(directory, name)) for name in job.result.get("files", []))

    def _run(
        self, job: RenderJob, compilation: Compilation, hashes: dict[str, str | None], lock: BinaryIO,
    ) -> None:
        root = compilation.project_root
        last_check = 0.0
        report = {}
        issues = []

        def progress(phase: str | None = None) -> None:
            nonlocal last_check
            now = monotonic()
            if phase is None and now - last_check < 0.2:
                return
            with TakeLibrary.open(root) as library:
                jobs = library.render_jobs
                if _get(jobs, job.episode, job.id).status == "cancelling":
                    raise _Cancelled
                if phase:
                    jobs.update(job.id, "running", phase)
            last_check = now

        with lock:
            cancelled = False
            message = None
            try:
                progress("Checking media")
                timeline, clips = schedule_episode(compilation, collect_errors=True, checkpoint=progress)
                for event in timeline["events"]:
                    if "issue" in event and (job.scene_id is None or event["scene_id"] == job.scene_id):
                        issues.append({"cue_id": event["id"], "message": event["issue"]})
                    if "media_path" in event and hashes[event["media_path"]] != event["media_sha256"]:
                        raise BuildError(f"{event['id']}: media changed during rendering. Start a new render.")
                    if room := event.get("room"):
                        if hashes[room["impulse_response_path"]] != room["impulse_response_sha256"]:
                            raise BuildError(f"{event['id']}: the room response changed during rendering. Start a new render.")
                if issues:
                    raise BuildError("Resolve the cue issues and try again.")
                if not timeline["total_frames"] or not clips:
                    raise BuildError("Add audio to the saved script before rendering.")

                output = _output(compilation.output_dir.parent)
                directory = managed_path(output, "review" if job.kind == "release" else ".studio-renders")
                directory.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=directory, prefix=".render-") as temporary:
                    staged = Path(temporary)
                    build_id = None
                    if job.kind == "scene":
                        progress("Mixing scene")
                        first, last, events = scene_range(job.scene_id, timeline, clips)
                        wav = staged / "preview.wav"
                        write_mix(wav, clips, timeline, frame_range=(first, last), checkpoint=progress)
                        segment = {**timeline, "total_frames": last - first, "events": [
                            {key: value - first if key in _FRAME_FIELDS else value for key, value in event.items()}
                            for event in events
                        ]}
                        write_timeline(staged / "timeline.json", segment, wav)
                    elif job.kind == "release":
                        inputs = release_inputs(compilation, (timeline, clips))
                        if inputs.cover:
                            cover = compilation.plan["release"]["cover"]
                            if hashes[cover] != inputs.revision["cover"]["sha256"]:
                                raise BuildError("The cover changed during rendering. Start a new render.")
                        build_id = stage_release_candidate(
                            compilation, inputs, staged, report, progress=progress, checkpoint=progress,
                        )
                    else:
                        executable = shutil.which("ffmpeg")
                        if executable is None:
                            raise BuildError("ffmpeg was not found on PATH. Install FFmpeg to render an episode.")
                        stage_build(
                            executable, compilation, timeline, clips, staged, report,
                            progress=progress, checkpoint=progress,
                        )
                        (staged / "qc-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

                    progress("Saving render")
                    files = sorted(path.name for path in staged.iterdir())
                    destination = managed_path(directory, build_id or job.id)
                    result = {"build_id": build_id, "files": files, "report": report}
                    with TakeLibrary.open(root) as library:
                        jobs = library.render_jobs
                        if _get(jobs, job.episode, job.id).status == "cancelling":
                            raise _Cancelled
                        if not publish_directory(staged, destination):
                            if build_id is None:
                                raise BuildError("The render destination already exists.")
                            _check_artifacts(destination, files)
                            verify_release_files(destination, read_candidate(destination, build_id)["files"])
                        jobs.update(job.id, "completed", "Ready", result=result)
                    return
            except _Cancelled:
                cancelled = True
            except (BuildError, PreviewError, sf.SoundFileError, StudioError, TakeError) as exc:
                message = str(exc)
            except Exception:
                logger.exception("Studio render failed")
                message = "Rendering stopped while accessing the workspace. Check the Studio terminal and try again."
            with TakeLibrary.open(root) as library:
                jobs = library.render_jobs
                if cancelled or _get(jobs, job.episode, job.id).status == "cancelling":
                    jobs.update(job.id, "cancelled", "Cancelled")
                else:
                    jobs.update(job.id, "failed", "Failed", message, {"issues": issues, "report": report})

    def _episode(self, project_id: str, episode: str) -> tuple[Path, Path]:
        project = self.audio.scripts._open(project_id)
        if episode not in project.episode_dirs:
            raise StudioError(404, "episode_not_found", "This episode is absent from the project.")
        root = project.document.file.path.parent
        check_state(root)
        return root, _output(project.episode_dirs[episode])

    def list(self, project_id: str, episode: str) -> list[RenderStatus]:
        root, output = self._episode(project_id, episode)
        with TakeLibrary.open(root) as library:
            jobs = library.render_jobs
            if (active := jobs.active()) and (lock := _try_lock(root)) is not None:
                with lock:
                    _recover(jobs, active)
            records = jobs.list(episode)
        if not records:
            return []
        signature = None
        approval = {}
        if any(job.status == "completed" for job in records):
            try:
                with self.audio.compilation(project_id, episode) as compilation:
                    signature, _ = self._snapshot(compilation)
                    approval = _read_record(managed_path(root, approval_path(compilation).relative_to(root).as_posix()))
            except StudioError as exc:
                if exc.status != 422:
                    raise
        return [self._describe(job, output, signature, approval) for job in records]

    def _describe(self, job: RenderJob, output: Path, signature: str | None, approval: dict) -> RenderStatus:
        build_id = job.result.get("build_id")
        outdated = job.status == "completed" and job.snapshot != signature
        exported = bool(build_id and _read_record(
            managed_path(_artifact_dir(output, job, exported=True), "manifest.json"),
        ).get("build_id") == build_id)
        return _status(
            job, outdated=outdated, exported=exported,
            approved=bool(build_id and not outdated and approval.get("build_id") == build_id),
        )

    def cancel(self, project_id: str, episode: str, job_id: str) -> RenderStatus:
        root, _ = self._episode(project_id, episode)
        with TakeLibrary.open(root) as library:
            jobs = library.render_jobs
            job = _get(jobs, episode, job_id)
            if job.status in ACTIVE:
                jobs.update(job.id, "cancelling", "Cancelling")
            return _status(_get(jobs, episode, job_id))

    def release(
        self, project_id: str, episode: str, job_id: str, revision: str, approval: MixApproval | None = None,
    ) -> RenderStatus:
        with self.audio.compilation(project_id, episode, revision) as compilation:
            root = compilation.project_root
            output = compilation.output_dir
            signature, _ = self._snapshot(compilation)
            with TakeLibrary.open(root) as library:
                job = _get(library.render_jobs, episode, job_id)
            build_id = job.result.get("build_id")
            if job.status != "completed" or not build_id:
                raise StudioError(409, "no_candidate", "Build and review a verified release candidate first.")
            if job.snapshot != signature:
                raise StudioError(409, "stale_render", "This release candidate is outdated. Build and review the current revision.")
            path = managed_path(root, approval_path(compilation).relative_to(root).as_posix())
            try:
                _check_artifacts(_artifact_dir(output, job), job.result["files"])
                if approval:
                    approve_compilation(compilation, build_id, approval.reviewer, notes=approval.notes)
                else:
                    destination = _artifact_dir(output, job, exported=True)
                    _check_artifacts(destination, job.result["files"], required=destination.exists())
                    publish_release(compilation, {}, expected_build_id=build_id)
            except (BuildError, PreviewError) as exc:
                raise StudioError(409, "release_error", str(exc)) from exc
            return self._describe(job, output, signature, _read_record(path))

    def artifact(
        self, project_id: str, episode: str, job_id: str, name: str, *, exported: bool = False,
    ) -> FileResponse:
        root, output = self._episode(project_id, episode)
        with TakeLibrary.open(root) as library:
            job = _get(library.render_jobs, episode, job_id)
        if job.status != "completed" or name not in job.result["files"] or (exported and not job.result["build_id"]):
            raise StudioError(404, "artifact_not_found", "This file is absent from the render.")
        directory = _artifact_dir(output, job, exported=exported)
        if exported and _read_record(managed_path(directory, "manifest.json")).get("build_id") != job.result["build_id"]:
            raise StudioError(404, "release_not_found", "Export the approved release to download its files.")
        path = managed_path(directory, name)
        if not _regular(path):
            raise StudioError(404, "artifact_not_found", "This file is absent from the render.")
        disposition = "attachment" if exported or path.suffix == ".html" else "inline"
        return FileResponse(path, filename=name, content_disposition_type=disposition)
