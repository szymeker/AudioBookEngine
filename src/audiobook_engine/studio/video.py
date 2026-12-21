"""Studio access to episode video projects, artwork and render jobs."""

import json
import logging
import re
import shutil
from contextlib import contextmanager
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic
from typing import Annotated, BinaryIO, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import Field

from audiobook_engine.build import BuildError
from audiobook_engine.project import ProjectError
from audiobook_engine.script import Identifier, NonBlank, SHA256
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput
from audiobook_engine.studio.contracts import MediaID, ProjectID, RevisionRequest, StudioError
from audiobook_engine.studio.job_store import RenderJob, RenderJobs
from audiobook_engine.studio.media import check_state
from audiobook_engine.studio.rendering import ACTIVE, _Cancelled, _recover, _regular, _try_lock
from audiobook_engine.studio.workspace import MAX_YAML_BYTES, Workspace, managed_path, read_input, staged_file
from audiobook_engine.take_library import TakeLibrary
from audiobook_engine.video.brief import prepare_brief
from audiobook_engine.video.build import TARGETS, build_video
from audiobook_engine.video.captions import archived_speech
from audiobook_engine.video.images import (
    MAX_IMAGE_BYTES, ImportEntry, import_images, read_index, select_image, verify_image,
)
from audiobook_engine.video.package import approve_video, candidate_status, release_video
from audiobook_engine.video.preview import render_preview
from audiobook_engine.video.sources import list_audio_sources
from audiobook_engine.video.status import video_status
from audiobook_engine.video.storyboard import Orientation, Span, read_timing, resolve_storyboard
from audiobook_engine.video.workspace import VideoError, VideoWorkspace, read_references, yaml_bytes

logger = logging.getLogger(__name__)
_PREVIEW_FILES = {"preview.mp4", "report.json", "subtitles.srt"}
_RELEASE_FILES = {
    "media": {"thumbnail.jpg", "subtitles.srt", *(f"{target}.mp4" for target in TARGETS)},
    "review": {"manifest.json", "approval.json", "report.json", "publishing.md", *(f"{target}-shots.jpg" for target in TARGETS)},
}


class StoryboardEdit(RevisionRequest):
    yaml: Annotated[str, Field(min_length=1, max_length=MAX_YAML_BYTES)] | None = None
    plan: dict | None = None


class BriefRequest(RevisionRequest):
    audio_build_id: SHA256
    span: Span | None = None
    references: list[Identifier] = Field(default_factory=list)


class BatchEntry(ImportEntry):
    file: MediaID


class BatchRequest(RevisionRequest):
    images: Annotated[list[BatchEntry], Field(min_length=1, max_length=100)]


class Selection(RevisionRequest):
    sha256: SHA256


class VideoRenderRequest(RevisionRequest):
    kind: Literal["preview", "build"]
    orientation: Orientation | None = None
    span: Span | None = None
    clip: Identifier | None = None
    targets: list[Literal["youtube", "spotify", "shorts"]] = Field(default_factory=list)


class VideoApproval(RevisionRequest):
    reviewer: NonBlank


def _snapshot(workspace: VideoWorkspace) -> tuple[str, InputFile | None]:
    try:
        file = read_input(workspace.path("video.yaml"))
    except FileNotFoundError:
        file = None
    manifest = read_input(workspace.project.manifest)
    revision = sha256(f"{manifest.sha256}:{file.sha256 if file else ''}".encode()).hexdigest()
    return revision, file


def _expect(workspace: VideoWorkspace, revision: str) -> InputFile | None:
    current, file = _snapshot(workspace)
    if current != revision:
        raise StudioError(409, "revision_conflict", "The storyboard or project changed on disk.")
    return file


def _view(workspace: VideoWorkspace) -> dict:
    revision, file = _snapshot(workspace)
    result = {"revision": revision, "yaml": file.text() if file else None, "plan": None, "issue": None}
    if file:
        try:
            resolved = resolve_storyboard(workspace, YamlInput.parse(file))
            result.update(
                plan=resolved.plan.model_dump(mode="json", by_alias=True, exclude_none=True),
                orientations=resolved.image_orientations,
            )
            result["status"] = asdict(video_status(workspace, resolved))
        except (BuildError, ScriptError, VideoError, OSError) as exc:
            result["issue"] = str(exc)
    return result


def _file_response(path: Path, *, attachment: bool = False) -> FileResponse:
    if not _regular(path):
        raise StudioError(404, "artifact_not_found", "This file is absent from the episode.")
    return FileResponse(path, filename=path.name, content_disposition_type="attachment" if attachment else "inline")


def _job_data(job: RenderJob) -> dict:
    return {"id": job.id, "kind": job.kind.removeprefix("video-"), "status": job.status,
            "phase": job.phase, "message": job.message, **job.result}


def _upload_dir(workspace: VideoWorkspace) -> Path:
    return managed_path(workspace.project.root, f".audiobook/studio-video-uploads/{workspace.episode}")


class VideoJobs:
    def start(self, workspace: VideoWorkspace, request: VideoRenderRequest, background: BackgroundTasks) -> dict:
        if request.kind == "build":
            if not request.targets or request.span is not None or request.orientation is not None:
                raise StudioError(422, "invalid_render", "Choose export targets for a video build.")
        elif request.targets or (request.span is not None and request.clip is not None):
            raise StudioError(422, "invalid_render", "Choose a range or a clip for the preview.")
        _expect(workspace, request.revision)
        root = workspace.project.root
        check_state(root)
        # Bind the accepted request to the selected artwork and storyboard before queuing the job.
        signature = self._signature(workspace, request)
        with TakeLibrary.open(root) as library:
            jobs = library.video_jobs
            lock = _try_lock(root, "studio-video.lock")
            active = jobs.active()
            if lock is None:
                if active and active.episode == workspace.episode and active.snapshot == signature:
                    return _job_data(active)
                raise StudioError(409, "video_busy", "Another video is rendering in this project.")
            try:
                if active:
                    _recover(jobs, active)
                job = jobs.add(uuid4().hex, workspace.episode, signature, f"video-{request.kind}", None)
            except BaseException:
                lock.close()
                raise
        background.add_task(self._run, workspace, job, request, lock)
        return _job_data(job)

    @staticmethod
    def _signature(workspace: VideoWorkspace, request: VideoRenderRequest) -> str:
        revision, _ = _snapshot(workspace)
        index = read_index(workspace)
        selected = {
            image_id: [entry.selected, entry.versions[entry.selected].model_dump(exclude={"notes"})]
            for image_id, entry in index.images.items()
        }
        return sha256(f"{revision}:{request.model_dump_json()}:{json.dumps(selected, sort_keys=True)}".encode()).hexdigest()

    def _run(self, workspace: VideoWorkspace, job: RenderJob, request: VideoRenderRequest, lock: BinaryIO) -> None:
        root = workspace.project.root
        last_check = 0.0

        def progress(phase: str | None = None) -> None:
            nonlocal last_check
            now = monotonic()
            if phase is None and now - last_check < 0.2:
                return
            with TakeLibrary.open(root) as library:
                jobs = library.video_jobs
                if jobs.get(job.episode, job.id).status == "cancelling":
                    raise _Cancelled
                if phase:
                    jobs.update(job.id, "running", phase)
            last_check = now
            if phase in ("Checking inputs", "Saving preview", "Saving candidate"):
                if job.snapshot != self._signature(workspace, request):
                    raise VideoError("The storyboard or artwork changed during rendering. Start a new render.")

        with lock:
            result = None
            message = None
            try:
                progress("Checking inputs")
                if request.kind == "preview":
                    destination = render_preview(
                        workspace, request.span, request.orientation, request.clip, progress=progress, checkpoint=progress,
                    )
                    folder = "preview"
                else:
                    destination = build_video(
                        workspace, tuple(request.targets), request.clip, progress=progress, checkpoint=progress,
                    )
                    folder = "build"
                report = json.loads((destination / "report.json").read_bytes())
                files = _PREVIEW_FILES if folder == "preview" else {
                    "manifest.json", *json.loads((destination / "manifest.json").read_bytes())["files"],
                }
                result = {"output": destination.name, "files": sorted(files & {p.name for p in destination.iterdir()}),
                          "report": report}
            except _Cancelled:
                pass
            except (BuildError, ProjectError, ScriptError, StudioError, VideoError, OSError) as exc:
                message = str(exc)
            except Exception:
                logger.exception("Studio video job failed")
                message = "Rendering stopped unexpectedly. Check the Studio terminal."
            with TakeLibrary.open(root) as library:
                jobs = library.video_jobs
                if result:
                    jobs.update(job.id, "completed", "Ready", result=result)
                elif jobs.get(job.episode, job.id).status == "cancelling":
                    jobs.update(job.id, "cancelled", "Cancelled")
                else:
                    jobs.update(job.id, "failed", "Failed", message)

    @contextmanager
    def records(self, workspace: VideoWorkspace):
        root = workspace.project.root
        check_state(root)
        with TakeLibrary.open(root) as library:
            jobs = library.video_jobs
            if (active := jobs.active()) and (lock := _try_lock(root, "studio-video.lock")) is not None:
                with lock:
                    _recover(jobs, active)
            yield jobs


def _find(jobs: RenderJobs, episode: str, job_id: str) -> RenderJob:
    if (job := jobs.get(episode, job_id)) is None:
        raise StudioError(404, "video_job_not_found", "This video job is absent from the episode.")
    return job


def add_video_routes(router: APIRouter, library: Workspace, write_header) -> None:
    base = "/projects/{project_id}/episodes/{episode_id}/video"
    writes = [Depends(write_header)]
    render_jobs = VideoJobs()

    def episode(project_id: ProjectID, episode_id: Identifier) -> VideoWorkspace:
        project = library._load(project_id, library.project_dir(project_id))
        if episode_id not in project.episode_dirs:
            raise StudioError(404, "episode_not_found", "This episode is absent from the project.")
        workspace = VideoWorkspace.open(episode_id, project.document.file.path)
        if workspace.directory != project.episode_dirs[episode_id]:
            raise StudioError(409, "revision_conflict", "The episode location changed on disk.")
        return workspace

    @router.get(f"{base}/sources")
    def sources(workspace=Depends(episode)):
        available, rejected = list_audio_sources(workspace.episode, workspace.project.manifest)
        return {
            "sources": [{"id": item.build_id, "title": item.title, "duration": item.duration_seconds} for item in available],
            "rejected": [asdict(item) for item in rejected],
            "references": {key: item.description for key, item in read_references(workspace).items()},
        }

    @router.get(f"{base}/sources/{{build_id}}/events")
    def events(build_id: SHA256, workspace=Depends(episode)):
        timing = read_timing(workspace, build_id)
        speech = archived_speech(timing)
        return {"sample_rate": timing.source.sample_rate, "events": [
            {**asdict(event), "text": speech.get(event.id)}
            for event in sorted(timing.events.values(), key=lambda event: event.start_frame)
        ]}

    @router.get(f"{base}/storyboard")
    def storyboard(workspace=Depends(episode)):
        return _view(workspace)

    @router.put(f"{base}/storyboard", dependencies=writes)
    def save_storyboard(payload: StoryboardEdit, project_id: ProjectID, workspace=Depends(episode)):
        if (payload.yaml is None) == (payload.plan is None):
            raise StudioError(422, "invalid_storyboard", "Provide a storyboard as YAML or as a structured plan.")
        data = payload.yaml.encode("utf-8") if payload.yaml is not None else yaml_bytes(payload.plan)
        if len(data) > MAX_YAML_BYTES:
            raise StudioError(413, "storyboard_too_large", "The storyboard exceeds the size limit.")
        with library.locked_project(project_id) as project:
            if workspace.episode not in project.episode_dirs:
                raise StudioError(409, "revision_conflict", "The episode location changed on disk.")
            workspace = replace(workspace, directory=project.episode_dirs[workspace.episode])
            _expect(workspace, payload.revision)
            path = workspace.path("video.yaml")
            resolve_storyboard(workspace, YamlInput.parse(InputFile(path, data)))
            path.parent.mkdir(parents=True, exist_ok=True)
            with staged_file(path, data) as staged:
                _expect(workspace, payload.revision)
                staged.replace(path)
        return _view(workspace)

    @router.post(f"{base}/brief", dependencies=writes)
    def brief(payload: BriefRequest, workspace=Depends(episode)):
        _expect(workspace, payload.revision)
        directory = prepare_brief(workspace, payload.audio_build_id, payload.span, tuple(payload.references))
        return {"id": directory.name, "files": sorted(
            path.relative_to(directory).as_posix() for path in directory.rglob("*") if _regular(path)
        )}

    @router.get(f"{base}/brief/{{revision}}/{{name:path}}")
    def brief_file(revision: SHA256, name: str, workspace=Depends(episode)):
        directory = workspace.path("output", "video", "brief", revision)
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or (
            name not in {"brief.md", "events.tsv", "video.yaml", "gaps.yaml", "references.yaml", "style.md"}
            and not (len(relative.parts) == 2 and relative.parts[0] == "references" and relative.suffix in {".png", ".jpg"})
        ):
            raise StudioError(404, "artifact_not_found", "This file is absent from the brief.")
        return _file_response(managed_path(directory, name), attachment=True)

    @router.post(f"{base}/uploads", status_code=201, dependencies=writes)
    async def upload(request: Request, workspace=Depends(episode)):
        directory = _upload_dir(workspace)
        directory.mkdir(parents=True, exist_ok=True)
        size = 0
        with NamedTemporaryFile(dir=directory, prefix=".upload-", delete=False) as file:
            temporary = Path(file.name)
            try:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_IMAGE_BYTES:
                        raise StudioError(413, "image_too_large", "An image exceeds the 32 MiB size limit.")
                    file.write(chunk)
                if not size:
                    raise StudioError(422, "empty_image", "Choose a PNG or JPEG file.")
                file.close()
                upload_id = uuid4().hex
                temporary.rename(managed_path(directory, upload_id))
            finally:
                temporary.unlink(missing_ok=True)
        return {"id": upload_id}

    @router.post(f"{base}/images", dependencies=writes)
    def import_batch(payload: BatchRequest, workspace=Depends(episode)):
        _expect(workspace, payload.revision)
        directory = _upload_dir(workspace)
        uploads = {item.file: managed_path(directory, item.file) for item in payload.images}
        if not all(_regular(path) for path in uploads.values()):
            raise StudioError(404, "upload_not_found", "A staged image is missing from this episode.")
        with TemporaryDirectory() as temporary:
            batch = Path(temporary)
            for name, path in uploads.items():
                shutil.copyfile(path, batch / name)
            manifest = batch / "images.yaml"
            manifest.write_bytes(yaml_bytes({"schema_version": 1, "episode": workspace.episode, "images": [
                item.model_dump(mode="json", exclude_unset=True) for item in payload.images
            ]}))
            _expect(workspace, payload.revision)
            results = import_images(workspace, manifest)
        for path in uploads.values():
            path.unlink(missing_ok=True)
        return {"results": [asdict(item) for item in results], "storyboard": _view(workspace)}

    @router.put(f"{base}/images/{{image_id}}/selection", dependencies=writes)
    def select(image_id: Identifier, payload: Selection, workspace=Depends(episode)):
        _expect(workspace, payload.revision)
        select_image(workspace, image_id, payload.sha256)
        return _view(workspace)

    @router.get(f"{base}/images/{{image_id}}/{{digest}}")
    def image(image_id: Identifier, digest: SHA256, workspace=Depends(episode)):
        indexed = read_index(workspace).images.get(image_id)
        if indexed is None or digest not in indexed.versions:
            raise StudioError(404, "image_not_found", "This image version is absent from the episode.")
        return _file_response(verify_image(workspace, digest, indexed.versions[digest]))

    @router.get(f"{base}/jobs")
    def jobs(workspace=Depends(episode)):
        with render_jobs.records(workspace) as records:
            return [_job_data(job) for job in records.list(workspace.episode)]

    @router.post(f"{base}/jobs", status_code=202, dependencies=writes)
    def start(payload: VideoRenderRequest, background: BackgroundTasks, workspace=Depends(episode)):
        return render_jobs.start(workspace, payload, background)

    @router.get(f"{base}/jobs/{{job_id}}")
    def job(job_id: MediaID, workspace=Depends(episode)):
        with render_jobs.records(workspace) as records:
            return _job_data(_find(records, workspace.episode, job_id))

    @router.post(f"{base}/jobs/{{job_id}}/cancel", dependencies=writes)
    def cancel(job_id: MediaID, workspace=Depends(episode)):
        with render_jobs.records(workspace) as records:
            job = _find(records, workspace.episode, job_id)
            if job.status in ACTIVE:
                records.update(job.id, "cancelling", "Cancelling")
            return _job_data(_find(records, workspace.episode, job_id))

    @router.get(f"{base}/artifacts/{{job_id}}/{{name}}")
    def artifact(job_id: MediaID, name: str, workspace=Depends(episode)):
        with render_jobs.records(workspace) as records:
            job = _find(records, workspace.episode, job_id)
        folder = job.kind.removeprefix("video-")
        allowed = _PREVIEW_FILES if folder == "preview" else set().union(*_RELEASE_FILES.values()) - {"approval.json"}
        filename = "subtitles.srt" if name == "captions.vtt" else name
        if job.status != "completed" or filename not in allowed or filename not in job.result["files"]:
            raise StudioError(404, "artifact_not_found", "This file is absent from the job.")
        path = workspace.path("output", "video", folder, job.result["output"], filename)
        if name == "captions.vtt" and _regular(path):
            srt = path.read_text(encoding="utf-8")
            timestamps = r"(?m)^(\d+:\d\d:\d\d),(\d{3}) --> (\d+:\d\d:\d\d),(\d{3})$"
            vtt = re.sub(timestamps, r"\1.\2 --> \3.\4", srt)
            return PlainTextResponse("WEBVTT\n\n" + vtt, media_type="text/vtt")
        return _file_response(path)

    @router.get(f"{base}/approvals/{{video_id}}")
    def approval(video_id: SHA256, workspace=Depends(episode)):
        status = candidate_status(workspace, video_id)
        directory = workspace.path("output", "video", "release", video_id)
        status["downloads"] = sorted(
            f"{folder}/{name}" for folder, names in _RELEASE_FILES.items() for name in names
            if _regular(managed_path(directory, f"{folder}/{name}"))
        )
        return status

    @router.post(f"{base}/approvals/{{video_id}}", dependencies=writes)
    def approve(video_id: SHA256, payload: VideoApproval, workspace=Depends(episode)):
        _expect(workspace, payload.revision)
        approve_video(workspace, video_id, payload.reviewer)
        return approval(video_id, workspace)

    @router.post(f"{base}/releases/{{video_id}}", dependencies=writes)
    def export(video_id: SHA256, payload: RevisionRequest, workspace=Depends(episode)):
        _expect(workspace, payload.revision)
        release_video(workspace, video_id)
        return approval(video_id, workspace)

    @router.get(f"{base}/releases/{{video_id}}/{{folder}}/{{name}}")
    def download(video_id: SHA256, folder: Literal["media", "review"], name: str, workspace=Depends(episode)):
        if name not in _RELEASE_FILES[folder]:
            raise StudioError(404, "artifact_not_found", "This file is absent from the release.")
        return _file_response(workspace.path("output", "video", "release", video_id, folder, name), attachment=True)
