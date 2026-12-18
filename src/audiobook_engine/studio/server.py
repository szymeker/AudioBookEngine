"""Serve the Studio's versioned API and local browser assets."""

import socket
import stat
import webbrowser
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from threading import Thread
from typing import Annotated

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from audiobook_engine.studio.contracts import (
    EpisodeAdd, EpisodeOrder, EpisodeRename, EpisodeScript, ErrorResponse, FieldIssue, ImportedScript, MediaID,
    MediaUpload, ProjectCreate, ProjectDetails, ProjectID, ProjectList, ProjectUpdate, ScriptImport, ScriptSave,
    StudioError,
)
from audiobook_engine.studio.media import WAV_TYPE, upload_wav
from audiobook_engine.studio.scripts import EpisodeScripts
from audiobook_engine.studio.workspace import Workspace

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

    @api.post(
        "/projects/{project_id}/media", status_code=201, dependencies=write,
        responses=_responses(404, 413, 415),
        openapi_extra={"requestBody": {"required": True, "content": {
            WAV_TYPE: {"schema": {"type": "string", "format": "binary"}},
        }}},
    )
    async def stage_wav(project_id: ProjectID, request: Request, response: Response) -> MediaUpload:
        media = await upload_wav(request, workspace, project_id)
        response.headers["Location"] = f"{API}/projects/{project_id}/media/{media.id}"
        return media

    @api.get(
        "/projects/{project_id}/media/{media_id}", response_class=FileResponse,
        responses={**_responses(404), 200: {"content": {
            WAV_TYPE: {"schema": {"type": "string", "format": "binary"}},
        }}},
    )
    def get_wav(project_id: ProjectID, media_id: MediaID) -> FileResponse:
        path = workspace.media_directory(project_id) / f"{media_id}.wav"
        try:
            metadata = path.lstat()
        except FileNotFoundError as exc:
            raise StudioError(404, "media_not_found", "This recording is absent from the project.") from exc
        if not stat.S_ISREG(metadata.st_mode):
            raise StudioError(404, "media_not_found", "This recording is absent from the project.")
        return FileResponse(path, stat_result=metadata, media_type=WAV_TYPE)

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
