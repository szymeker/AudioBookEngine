"""Serve the Studio's versioned API and local browser assets."""

import socket
import webbrowser
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from threading import Thread
from typing import Annotated

import uvicorn
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from audiobook_engine.build import BuildError
from audiobook_engine.project import ProjectError
from audiobook_engine.script import Identifier, SHA256
from audiobook_engine.script_input import ScriptError
from audiobook_engine.studio.audio import EpisodeAudio
from audiobook_engine.studio.browse import ProjectBrowser
from audiobook_engine.studio.contracts import (
    AssetBrowser, AuditionRequest, CastBrowser, CreditAuthorization, CreditConfirmation, CueTakes, EffectGeneration,
    EffectQuote, EffectRequest, EpisodeAdd, EpisodeOrder, EpisodeRename, EpisodeScript, ErrorResponse, FieldIssue,
    GeneratedEffect, ImportedScript, MediaID, MediaUpload, MixApproval, ProjectCreate, ProjectDetails, ProjectID,
    ProjectAsset, ProjectList, ProjectUpdate, RegisterAsset, RegisterProjectAsset, RenderRequest, RenderStatus, RevisionRequest,
    ScriptImport, ScriptSave, StudioError, SynthesisQuote,
    SynthesisRequest, SynthesisReview, SynthesisSettlement, SynthesisStatus, TakeChange, TakeID,
)
from audiobook_engine.studio.effects import StudioEffects
from audiobook_engine.studio.media import MP3_TYPE, WAV_TYPE, media_path, upload_audio
from audiobook_engine.studio.rendering import StudioRendering
from audiobook_engine.studio.scripts import EpisodeScripts
from audiobook_engine.studio.synthesis import StudioSynthesis
from audiobook_engine.studio.video import add_video_routes
from audiobook_engine.studio.workspace import Workspace
from audiobook_engine.take_library import TakeError
from audiobook_engine.video.workspace import VideoError

HOST = "127.0.0.1"
API = "/api/v1"
WRITE_HEADER = "X-Audiobook-Studio"
_write_header = APIKeyHeader(
    name=WRITE_HEADER, scheme_name="StudioWrite", auto_error=False,
    description="Send the value 1 for every write request.",
)


def _require_write_header(value: Annotated[str | None, Depends(_write_header)]) -> None:
    if value != "1":
        raise StudioError(403, "write_header_required", f"Send {WRITE_HEADER}: 1 for write requests.")


def _error(error: StudioError) -> JSONResponse:
    return JSONResponse(ErrorResponse(error=error.detail).model_dump(mode="json"), status_code=error.status)


def _responses(*statuses: int) -> dict:
    return {status: {"model": ErrorResponse} for status in statuses}


def create_app(
    workspace_root: Path, *, port: int = 8765, ui_dir: Path | None = None, open_browser: bool = False,
) -> FastAPI:
    workspace = Workspace(workspace_root)
    scripts = EpisodeScripts(workspace)
    audio = EpisodeAudio(scripts)
    browser = ProjectBrowser(audio)
    effects = StudioEffects(scripts)
    synthesis = StudioSynthesis(audio)
    rendering = StudioRendering(audio)
    authority = f"{HOST}:{port}"
    origin = f"http://{authority}"
    bundle = ui_dir.expanduser().resolve() if ui_dir else Path(__file__).with_name("web")
    if ui_dir is not None and not (bundle / "index.html").is_file():
        raise ValueError("The Studio UI directory must contain a built index.html.")
    has_bundle = (bundle / "index.html").is_file()
    if has_bundle:
        bundle = bundle.resolve()
        if bundle.is_relative_to(workspace.root) or workspace.root.is_relative_to(bundle):
            raise ValueError("The Studio UI directory and project workspace must be separate.")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if open_browser:
            Thread(target=webbrowser.open, args=(origin,), daemon=True).start()
        yield

    app = FastAPI(
        title="Audiobook Studio API", version="1.0.0", lifespan=lifespan,
        openapi_url=f"{API}/openapi.json", docs_url=None, redoc_url=None, redirect_slashes=False,
    )

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        hosts = request.headers.getlist("host")
        origins = request.headers.getlist("origin")
        if hosts != [authority]:
            response = _error(StudioError(403, "untrusted_host", "Use the Studio's loopback address."))
        elif (origins and origins != [origin]) or request.headers.get("sec-fetch-site") == "cross-site":
            response = _error(StudioError(403, "untrusted_origin", "Open the Studio directly in your browser."))
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; "
            "img-src 'self' data:; media-src 'self' blob:"
        )
        return response

    @app.exception_handler(StudioError)
    async def studio_error(_: Request, error: StudioError) -> JSONResponse:
        return _error(error)

    @app.exception_handler(TakeError)
    async def take_error(_: Request, error: TakeError) -> JSONResponse:
        return _error(StudioError(409, "take_error", str(error)))

    @app.exception_handler(VideoError)
    @app.exception_handler(BuildError)
    @app.exception_handler(ProjectError)
    @app.exception_handler(ScriptError)
    async def video_error(_: Request, error: Exception) -> JSONResponse:
        return _error(StudioError(422, "video_error", str(error)))

    @app.exception_handler(OSError)
    async def io_error(_: Request, error: OSError) -> JSONResponse:
        return _error(StudioError(500, "workspace_io", "The Studio could not access the workspace."))

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> JSONResponse:
        code = HTTPStatus(error.status_code)
        response = _error(StudioError(code, code.name.lower(), code.phrase))
        if error.headers:
            response.headers.update(error.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
        fields = [
            FieldIssue(path=list(item["loc"]), code=item["type"], message=item["msg"])
            for item in error.errors()
        ]
        return _error(StudioError(422, "validation_error", "Check the request fields.", *fields))

    api = APIRouter(prefix=API, responses=_responses(403, 422, 500))
    write = [Depends(_require_write_header)]

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/projects")
    def projects() -> ProjectList:
        return workspace.list_projects()

    @api.post("/projects", status_code=201, dependencies=write, responses=_responses(409))
    def create_project(payload: ProjectCreate, response: Response) -> ProjectDetails:
        project = workspace.create(payload)
        response.headers["Location"] = f"{API}/projects/{project.id}"
        return project

    @api.get("/projects/{project_id}", responses=_responses(404))
    def get_project(project_id: ProjectID) -> ProjectDetails:
        return workspace.get(project_id)

    @api.get("/projects/{project_id}/assets", responses=_responses(404, 422))
    def get_assets(project_id: ProjectID) -> AssetBrowser:
        return browser.assets(project_id)

    @api.post("/projects/{project_id}/assets", status_code=201, dependencies=write, responses=_responses(404, 409))
    def add_asset(project_id: ProjectID, payload: RegisterProjectAsset) -> ProjectAsset:
        return browser.add_asset(project_id, payload)

    @api.get("/projects/{project_id}/assets/{asset_id}/audio", response_class=FileResponse, responses=_responses(404, 422))
    def asset_file(project_id: ProjectID, asset_id: Identifier, episode_id: Identifier | None = None) -> Response:
        return browser.asset_file(project_id, asset_id, episode_id)

    @api.get("/projects/{project_id}/cast", responses=_responses(404, 422))
    def get_cast(project_id: ProjectID) -> CastBrowser:
        return browser.cast(project_id)

    @api.patch("/projects/{project_id}", dependencies=write, responses=_responses(404, 409))
    def update_project(project_id: ProjectID, payload: ProjectUpdate) -> ProjectDetails:
        return workspace.update(project_id, payload)

    @api.post("/projects/{project_id}/episodes", status_code=201, dependencies=write, responses=_responses(404, 409))
    def add_episode(project_id: ProjectID, payload: EpisodeAdd) -> ProjectDetails:
        return workspace.add_episode(project_id, payload)

    @api.put("/projects/{project_id}/episodes/order", dependencies=write, responses=_responses(404, 409))
    def order_episodes(project_id: ProjectID, payload: EpisodeOrder) -> ProjectDetails:
        return workspace.reorder_episodes(project_id, payload)

    @api.patch("/projects/{project_id}/episodes/{episode_id}", dependencies=write, responses=_responses(404, 409))
    def rename_episode(project_id: ProjectID, episode_id: str, payload: EpisodeRename) -> ProjectDetails:
        return workspace.rename_episode(project_id, episode_id, payload)

    script_path = "/projects/{project_id}/episodes/{episode_id}/script"

    @api.get(script_path, responses=_responses(404))
    def get_script(project_id: ProjectID, episode_id: str) -> EpisodeScript:
        return scripts.get(project_id, episode_id)

    @api.put(script_path, dependencies=write, responses=_responses(404, 409))
    def save_script(project_id: ProjectID, episode_id: str, payload: ScriptSave) -> EpisodeScript:
        return scripts.save(project_id, episode_id, payload)

    @api.post(f"{script_path}/import", dependencies=write, responses=_responses(404))
    def import_script(project_id: ProjectID, episode_id: str, payload: ScriptImport) -> ImportedScript:
        return scripts.import_script(project_id, episode_id, payload)

    audio_path = "/projects/{project_id}/episodes/{episode_id}/audio"

    @api.post(f"{audio_path}/assets", dependencies=write, responses=_responses(404, 409))
    def register_asset(project_id: ProjectID, episode_id: str, payload: RegisterAsset) -> EpisodeScript:
        return scripts.register_asset(project_id, episode_id, payload)

    @api.post(f"{audio_path}/effects/estimate", dependencies=write, responses=_responses(404, 409))
    def estimate_effect(project_id: ProjectID, episode_id: str, payload: EffectRequest) -> EffectQuote:
        return effects.review(project_id, episode_id, payload)

    @api.post(f"{audio_path}/effects", dependencies=write, responses=_responses(404, 409))
    def generate_effect(project_id: ProjectID, episode_id: str, payload: EffectGeneration) -> GeneratedEffect:
        return effects.generate(project_id, episode_id, payload)

    @api.get(f"{audio_path}/cues/{{cue_id}}/takes", responses=_responses(404, 409))
    def cue_takes(project_id: ProjectID, episode_id: str, cue_id: Identifier, revision: SHA256) -> CueTakes:
        return audio.takes(project_id, episode_id, cue_id, revision)

    @api.post(f"{audio_path}/cues/{{cue_id}}/takes", dependencies=write, responses=_responses(404, 409))
    def change_take(project_id: ProjectID, episode_id: str, cue_id: Identifier, payload: TakeChange) -> CueTakes:
        return audio.change(project_id, episode_id, cue_id, payload)

    @api.get("/projects/{project_id}/takes/{take_id}", response_class=FileResponse, responses=_responses(404, 409))
    def take_file(project_id: ProjectID, take_id: TakeID) -> FileResponse:
        return audio.take_file(project_id, take_id)

    @api.post(
        f"{audio_path}/audition", dependencies=write,
        responses={**_responses(404, 409), 200: {"content": {"multipart/form-data": {}}}}, response_class=Response,
    )
    def audition(project_id: ProjectID, episode_id: str, payload: AuditionRequest) -> Response:
        return audio.audition(project_id, episode_id, payload)

    review_path = f"{audio_path}/synthesis"

    @api.post(review_path, dependencies=write, responses=_responses(404, 409))
    def review_synthesis(project_id: ProjectID, episode_id: str, payload: SynthesisReview) -> SynthesisQuote:
        return synthesis.review(project_id, episode_id, payload)

    @api.post(f"{review_path}/{{review_id}}", status_code=202, dependencies=write, responses=_responses(404, 409))
    def start_synthesis(
        project_id: ProjectID, episode_id: str, review_id: MediaID, payload: CreditAuthorization,
        background: BackgroundTasks,
    ) -> SynthesisStatus:
        return synthesis.start(project_id, episode_id, review_id, payload.max_credits, background)

    @api.get(f"{review_path}/{{review_id}}", responses=_responses(404, 409))
    def synthesis_status(project_id: ProjectID, episode_id: str, review_id: MediaID) -> SynthesisStatus:
        return synthesis.status(project_id, episode_id, review_id)

    @api.post(f"{review_path}/{{review_id}}/cancel", dependencies=write, responses=_responses(404))
    def cancel_synthesis(project_id: ProjectID, episode_id: str, review_id: MediaID) -> SynthesisStatus:
        return synthesis.cancel(project_id, episode_id, review_id)

    requests_path = "/projects/{project_id}/synthesis/requests"

    @api.get(requests_path, responses=_responses(404, 409))
    def outstanding_synthesis(project_id: ProjectID) -> list[SynthesisRequest]:
        return synthesis.outstanding(project_id)

    @api.post(f"{requests_path}/{{request_id}}", dependencies=write, responses=_responses(404, 409))
    def settle_synthesis(
        project_id: ProjectID, request_id: TakeID, payload: CreditConfirmation,
    ) -> SynthesisSettlement:
        return synthesis.settle(project_id, request_id, payload)

    render_path = "/projects/{project_id}/episodes/{episode_id}/renders"
    job_path = f"{render_path}/{{job_id}}"

    @api.get(render_path, responses=_responses(404))
    def list_renders(project_id: ProjectID, episode_id: str) -> list[RenderStatus]:
        return rendering.list(project_id, episode_id)

    @api.post(render_path, status_code=202, dependencies=write, responses=_responses(404, 409))
    def start_render(
        project_id: ProjectID, episode_id: str, payload: RenderRequest, background: BackgroundTasks,
    ) -> RenderStatus:
        return rendering.start(project_id, episode_id, payload, background)

    @api.post(f"{job_path}/cancel", dependencies=write, responses=_responses(404))
    def cancel_render(project_id: ProjectID, episode_id: str, job_id: MediaID) -> RenderStatus:
        return rendering.cancel(project_id, episode_id, job_id)

    @api.post(f"{job_path}/approve", dependencies=write, responses=_responses(404, 409))
    def approve_render(
        project_id: ProjectID, episode_id: str, job_id: MediaID, payload: MixApproval,
    ) -> RenderStatus:
        return rendering.release(project_id, episode_id, job_id, payload.revision, payload)

    @api.post(f"{job_path}/export", dependencies=write, responses=_responses(404, 409))
    def export_render(
        project_id: ProjectID, episode_id: str, job_id: MediaID, payload: RevisionRequest,
    ) -> RenderStatus:
        return rendering.release(project_id, episode_id, job_id, payload.revision)

    @api.get(f"{job_path}/files/{{name}}", response_class=FileResponse, responses=_responses(404))
    def render_file(project_id: ProjectID, episode_id: str, job_id: MediaID, name: str) -> FileResponse:
        return rendering.artifact(project_id, episode_id, job_id, name)

    @api.get(f"{job_path}/downloads/{{name}}", response_class=FileResponse, responses=_responses(404))
    def release_download(project_id: ProjectID, episode_id: str, job_id: MediaID, name: str) -> FileResponse:
        return rendering.artifact(project_id, episode_id, job_id, name, exported=True)

    @api.post(
        "/projects/{project_id}/media", status_code=201, dependencies=write,
        responses=_responses(404, 413, 415),
        openapi_extra={"requestBody": {"required": True, "content": {
            WAV_TYPE: {"schema": {"type": "string", "format": "binary"}},
            MP3_TYPE: {"schema": {"type": "string", "format": "binary"}},
        }}},
    )
    async def stage_audio(project_id: ProjectID, request: Request, response: Response) -> MediaUpload:
        media = await upload_audio(request, workspace, project_id)
        response.headers["Location"] = f"{API}/projects/{project_id}/media/{media.id}"
        return media

    @api.get(
        "/projects/{project_id}/media/{media_id}", response_class=FileResponse,
        responses={**_responses(404), 200: {"content": {
            WAV_TYPE: {"schema": {"type": "string", "format": "binary"}},
        }}},
    )
    def get_wav(project_id: ProjectID, media_id: MediaID) -> FileResponse:
        return FileResponse(media_path(workspace, project_id, media_id), media_type=WAV_TYPE)

    add_video_routes(api, workspace, _require_write_header)
    app.include_router(api)
    if has_bundle:
        app.mount("/", StaticFiles(directory=bundle, html=True), name="studio-ui")
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def index() -> str:
            return (
                '<!doctype html><html lang="en"><meta charset="utf-8"><title>Audiobook Studio</title>'
                '<h1>Audiobook Studio</h1><p>The local backend is running.</p>'
                f'<p><a href="{API}/openapi.json">Studio API contract</a></p></html>'
            )
    return app


def run_studio(workspace: Path, *, port: int, ui_dir: Path | None, open_browser: bool) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((HOST, port))
        listener.listen()
        port = listener.getsockname()[1]
        app = create_app(workspace, port=port, ui_dir=ui_dir, open_browser=open_browser)
        config = uvicorn.Config(app, host=HOST, port=port, proxy_headers=False, ws="none")
        print(f"Audiobook Studio is available at http://{HOST}:{port}", flush=True)
        uvicorn.Server(config).run(sockets=[listener])
