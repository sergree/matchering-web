# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The local HTTP API and the lifetime of the server."""

import logging
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Literal, cast
from urllib.parse import quote, urlsplit

import matchering as mg
from fastapi import Cookie, FastAPI, File, Header, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .jobs import Conflict, Job, JobManager, JobStage, Stage, State, split_code
from .settings import MB, Settings
from .storage import DISK_FULL, FULL_DISK, Rejected, Session, Storage

API = "/api/v1"
FILES = f"{API}/files"
COOKIE = "matchering_session"
MARKER = "X-Matchering"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Room around the file for the multipart boundary and the headers of its part
FORM_MARGIN = 64 * 1024
DOWNLOAD_CHUNK = 64 * 1024
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
SESSION_REQUIRED = "Call POST /api/v1/session first and send its cookie"
UNKNOWN_FILE = "The mix or reference is missing or has expired. Upload it again."
UNKNOWN_JOB = "Unknown job"
UNKNOWN_OUTPUT = "This output does not exist or is not ready yet"
FORBIDDEN = {"description": "No or expired session cookie, a foreign Origin, or a missing X-Matchering header"}
# The body FastAPI and Starlette send for a request that they could not parse
DETAIL = {"schema": {"type": "object", "properties": {"detail": {"type": "string"}}, "required": ["detail"]}}
# What the server answers either with its own code or with the list of FastAPI
OWN_OR_DETAIL = {
    "application/json": {
        "schema": {
            "anyOf": [{"$ref": "#/components/schemas/Error"}, {"$ref": "#/components/schemas/HTTPValidationError"}]
        }
    }
}
PUBLIC = frozenset({("post", f"{API}/session")})
SessionCookie = Annotated[str | None, Cookie(alias=COOKIE, description="Cookie set by POST /api/v1/session")]
Marker = Annotated[str, Header(alias=MARKER, pattern="^1$", description="Always 1")]
ItemState = Literal["queued", "running", "done", "failed", "cancelled"]


class ApiError(Exception):
    """A request that the server refuses, with a stable code."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Error(BaseModel):
    """Why the server refused a request."""

    code: str = Field(description="Stable identifier of the reason")
    message: str = Field(description="Short English text without server paths")


class SessionInfo(BaseModel):
    """A new or continued session."""

    created: bool = Field(description="True when the server opened a new session")
    expires_in: int = Field(description="Seconds without requests before the session ends")


class FileInfo(BaseModel):
    """A stored track that jobs can use."""

    file_id: str
    name: str = Field(description="The sent file name, for display only")
    size: int = Field(description="File size in bytes")
    format: str = Field(description="Container format, such as WAV or FLAC")
    subtype: str = Field(description="Encoding, such as PCM_16")
    sample_rate: int = Field(description="Sample rate in Hz")
    channels: int = Field(description="One or two")
    frames: int = Field(description="Number of samples per channel")
    duration: float = Field(description="Length in seconds")


class JobRequest(BaseModel):
    """Each mix gets one master in two bit depths, using the same set of references."""

    model_config = ConfigDict(extra="forbid")

    target_ids: list[str] = Field(
        min_length=1, description="Uploaded mixes, in the order to master them. Each file ID appears once"
    )
    reference_ids: list[str] = Field(
        min_length=1, description="Equally weighted reference tracks. Each file ID appears once"
    )

    @field_validator("target_ids", "reference_ids")
    @classmethod
    def _once(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("Each file ID can appear only once per list.")
        return ids


class JobAccepted(BaseModel):
    """A job that the queue has taken."""

    job_id: str
    state: State


class ItemError(BaseModel):
    """Why a mix has no master."""

    code: int | None = Field(default=None, description="Matchering error code; absent when the cause is unknown")
    message: str


class Item(BaseModel):
    """One mix of a job."""

    target_id: str
    state: ItemState
    stage: Stage | None = Field(default=None, description="Stage the library is in; only while the mix runs")
    error: ItemError | None = Field(default=None, description="Only when the state is failed")
    wav16: str | None = Field(default=None, description="Link to the 16-bit WAV master")
    wav24: str | None = Field(default=None, description="Link to the 24-bit WAV master")
    preview_target: str | None = Field(default=None, description="Link to the WAV preview of the mix")
    preview_result: str | None = Field(default=None, description="Link to the WAV preview of the master")


class JobError(BaseModel):
    """Why a job as a whole stopped, or why a job has no ZIP."""

    code: int | None = Field(
        default=None, description="Matchering error code; absent when the cause is not an error of the library"
    )
    message: str
    reference_id: str | None = Field(default=None, description="The reference the error is about, when it is about one")


class JobStatus(BaseModel):
    """What the server knows about a job."""

    job_id: str
    state: State
    stage: JobStage | None = Field(default=None, description="What the job does; only while it runs")
    reference_count: int | None = Field(
        default=None, description="How many references the job has; only during analysis"
    )
    reference_index: int | None = Field(
        default=None, description="Place of the reference being analyzed, from 1; only during analysis"
    )
    reference_id: str | None = Field(default=None, description="The reference being analyzed; only during analysis")
    items: list[Item] = Field(description="One item per mix, in the order of the request")
    error: JobError | None = Field(
        default=None,
        description="Why the job stopped as a whole, or why it has no ZIP; a mix keeps its own error. "
        "A reference that fails is named here, except in a job with one mix and one reference, "
        "where the library reports it on the mix",
    )
    zip: str | None = Field(
        default=None,
        description="ZIP of the 16-bit and 24-bit masters for each completed mix. Available only for jobs "
        "with multiple mixes, after the server successfully creates the archive.",
    )
    expires_at: datetime | None = Field(default=None, description="Until when the results can be downloaded, in UTC")


def _library(code: int) -> str:
    """The text that the library sends with one of its error codes."""
    return split_code(str(mg.ModuleError(mg.Code(code))))[1]


def _links(job: str, first: int) -> dict[str, str]:
    names = ("wav16", "wav24", "preview_target", "preview_result")
    return {name: f"/api/v1/jobs/{job}/files/o{number}" for number, name in enumerate(names, start=first)}


def _example(summary: str, **status: object) -> dict[str, object]:
    return {"summary": summary, "value": {"job_id": "j1", **status}}


_QUEUED = [{"target_id": f"mix{number}", "state": "queued"} for number in (1, 2, 3)]
_CANCELLED = [{"target_id": f"mix{number}", "state": "cancelled"} for number in (1, 2, 3)]

# One job of three mixes and two references on its way, for the schema and its readers.
# The texts of the library come from the library itself, so they cannot drift from what the server answers.
STATUS_EXAMPLES = {
    "analyzing": _example(
        "The second reference is being analyzed",
        state="running",
        stage="analyzing",
        reference_count=2,
        reference_index=2,
        reference_id="ref2",
        items=_QUEUED,
    ),
    "mastering": _example(
        "The second mix is being mastered, the first can be downloaded",
        state="running",
        stage="mastering",
        items=[
            {"target_id": "mix1", "state": "done", **_links("j1", 1)},
            {"target_id": "mix2", "state": "running", "stage": "matching_eq"},
            {"target_id": "mix3", "state": "queued"},
        ],
    ),
    "partial": _example(
        "One mix failed, the others can be downloaded",
        state="partial",
        items=[
            {"target_id": "mix1", "state": "done", **_links("j1", 1)},
            {"target_id": "mix2", "state": "failed", "error": {"code": 4005, "message": _library(4005)}},
            {"target_id": "mix3", "state": "done", **_links("j1", 5)},
        ],
        zip="/api/v1/jobs/j1/files/z1",
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
    "reference failed": _example(
        "A reference cannot be analyzed, so no mix is mastered",
        state="failed",
        items=_CANCELLED,
        error={"code": 4109, "message": _library(4109), "reference_id": "ref2"},
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
}
STATUS_RESPONSE = {
    "description": "The job while it runs and after it ended",
    "content": {"application/json": {"examples": STATUS_EXAMPLES}},
}


class LocalOnly:
    """Keep other web pages and other host names away from the local API."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            error = _gate(scope)
            if error is not None:
                await _reject(error)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the server, by default from the MGW_ environment variables."""
    settings = settings if settings is not None else Settings.from_env()
    logging.basicConfig(format=LOG_FORMAT)
    # Uvicorn leaves the root logger alone: libraries stay quiet, jobs report how they ended
    logging.getLogger("matchering_web").setLevel(logging.INFO)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        storage = Storage(settings)
        storage.open()
        jobs = JobManager(storage, f"{API}/jobs")
        jobs.start()
        app.state.storage = storage
        app.state.jobs = jobs
        try:
            yield
        finally:
            jobs.stop()

    app = FastAPI(
        title="Matchering Web",
        version=__version__,
        summary="Local API that masters one or more mixes using reference tracks",
        description=(
            "Upload your mixes and references, then start a job. Check its status to download two WAV masters "
            "and two previews per completed mix. For multiple mixes, the server also tries to create a ZIP. "
            "Uploads and results expire after the configured retention period."
        ),
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        max_body_size=settings.max_upload_bytes + FORM_MARGIN,
    )
    app.add_middleware(LocalOnly)
    app.add_exception_handler(ApiError, _handle_api_error)
    app.add_exception_handler(HTTPException, _handle_http_error)
    app.openapi = _session_required(app)

    @app.post(
        f"{API}/session",
        response_model=SessionInfo,
        summary="Open or continue a session",
        description=(
            "Open a session or continue the one in the cookie. "
            "The response sets an HttpOnly cookie: send it with every other request."
        ),
        responses={403: {"description": "The X-Matchering header is missing"}},
    )
    async def post_session(request: Request, marker: Marker, token: SessionCookie = None) -> Response:
        storage, _ = _parts(request)
        session, created = storage.start_session(token)
        response = JSONResponse(SessionInfo(created=created, expires_in=settings.ttl_sec).model_dump())
        response.set_cookie(COOKIE, session.token, httponly=True, samesite="strict")
        return response

    @app.post(
        FILES,
        status_code=201,
        response_model=FileInfo,
        form_limits={"max_files": 1, "max_fields": 0},
        summary="Upload one track",
        description=(
            "Send one audio file in the `file` field of a multipart form. "
            "The server checks and stores it, and several jobs may use it. Nothing is mastered by an upload."
        ),
        responses={
            400: {
                "description": "The multipart form itself is broken, for example two files or an extra field",
                "content": {"application/json": DETAIL},
            },
            403: {"model": Error} | FORBIDDEN,
            413: {
                "description": "The upload is larger than the upload limit: plain text from the body limit, "
                "JSON when the file alone is too large",
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/Error"}},
                    "text/plain": {"schema": {"type": "string"}},
                },
            },
            422: {
                "description": "Malformed request, or a file that the server does not keep (the code says why)",
                "content": OWN_OR_DETAIL,
            },
            507: {
                "model": Error,
                "description": "Not enough disk space on the server for this upload, "
                "while it arrives or while the server stores it",
            },
        },
    )
    async def post_file(
        request: Request,
        file: Annotated[UploadFile, File(description="One local audio file")],
        marker: Marker,
        token: SessionCookie = None,
    ) -> FileInfo:
        storage, _ = _parts(request)
        session = _session(storage, token)
        if (file.size or 0) > settings.max_upload_bytes:
            raise ApiError(413, "file_too_large", f"The file exceeds {settings.max_upload_bytes // MB} MiB.")
        try:
            record = await run_in_threadpool(storage.add_file, session, file.file, file.filename)
        except Rejected as error:
            raise ApiError(error.status, error.code, error.message) from error
        if record is None:
            raise ApiError(403, "session_required", SESSION_REQUIRED)
        return FileInfo(file_id=record.file_id, name=record.name, size=record.size, **asdict(record.meta))

    @app.post(
        f"{API}/jobs",
        status_code=202,
        response_model=JobAccepted,
        summary="Start mastering",
        description=(
            "Matchering masters the mixes in order, using the same blend of equally weighted references for each mix. "
            f"A job can include up to {settings.max_files} files, counting both mixes and references. "
            f"The combined size limit is {settings.max_total_bytes // MB} MiB for uploads and "
            f"{settings.max_total_decoded_bytes // MB} MiB for decoded audio. "
            "Use a new Idempotency-Key for each job. While the job is available, retrying the same request "
            "returns the original job even if disk space has run out. Reusing the key with different files "
            "or a different order returns HTTP 409."
        ),
        responses={
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": UNKNOWN_FILE},
            409: {"model": Error, "description": "The key was already used for another request in this session"},
            422: {
                "description": "Malformed request, or more files, bytes, or decoded audio than one job may take",
                "content": OWN_OR_DETAIL,
            },
            507: {
                "model": Error,
                "description": "Not enough disk space on the server for the results of this job. "
                "The message says how much has to be free, reserve included",
            },
        },
    )
    async def post_job(
        request: Request,
        body: JobRequest,
        marker: Marker,
        key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=200, description="One key per intent")
        ],
        token: SessionCookie = None,
    ) -> JobAccepted:
        storage, jobs = _parts(request)
        session = _session(storage, token)
        try:
            job = jobs.submit(session, body.target_ids, body.reference_ids, key)
        except Conflict as error:
            raise ApiError(409, "idempotency_conflict", "This key was already used for other files") from error
        except Rejected as error:
            raise ApiError(error.status, error.code, error.message) from error
        if job is None:
            raise ApiError(404, "unknown_file", UNKNOWN_FILE)
        return JobAccepted(job_id=job.job_id, state=job.state)

    @app.get(
        f"{API}/jobs/{{job_id}}",
        response_model=JobStatus,
        response_model_exclude_none=True,
        summary="Read a job",
        description=(
            "Download each mix as soon as it is ready. For multiple mixes, check for a zip link when the job ends. "
            "If the archive fails, the individual WAV files are still available. "
            "While the job runs it names its stage and, during analysis, the reference it reads. "
            "A running item names the stage of the library, a done item has four links, and a failed item carries "
            "a Matchering error code and message when the library has one."
        ),
        responses={
            200: STATUS_RESPONSE,
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": UNKNOWN_JOB},
        },
    )
    async def get_job(request: Request, job_id: str, token: SessionCookie = None) -> dict[str, Any]:
        _, jobs = _parts(request)
        return jobs.status(_job(request, token, job_id))

    @app.get(
        f"{API}/jobs/{{job_id}}/files/{{output_id}}",
        response_class=StreamingResponse,
        summary="Download a WAV or a ZIP",
        description=(
            "Use a link from the job status to download a file. Each completed mix has four WAV links, "
            "even while the next mix is running. Download the ZIP only if the job status includes a `zip` link."
        ),
        responses={
            200: {
                "description": "The whole WAV file, or the ZIP with both masters of every done mix",
                "content": {
                    "audio/wav": {"schema": {"type": "string"}},
                    "application/zip": {"schema": {"type": "string"}},
                },
            },
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": "Unknown, foreign, expired, or not finished yet"},
        },
    )
    async def get_output(
        request: Request, job_id: str, output_id: str, token: SessionCookie = None
    ) -> StreamingResponse:
        storage, _ = _parts(request)
        job = _job(request, token, job_id)
        try:
            handle, output = storage.open_output(job.folder, output_id)
        except KeyError as error:
            raise ApiError(404, "unknown_output", UNKNOWN_OUTPUT) from error
        size = os.fstat(handle.fileno()).st_size
        return Download(
            _chunks(handle),
            media_type="application/zip" if output.kind == "zip" else "audio/wav",
            headers={"Content-Disposition": _attachment(output.filename), "Content-Length": str(size)},
        )

    @app.post(
        f"{API}/jobs/{{job_id}}/cancel",
        response_model=JobStatus,
        response_model_exclude_none=True,
        summary="Cancel a job",
        description=(
            "Cancel a queued or running job. Completed mixes remain available for download. "
            "Repeating the request is safe. Once all mixes have finished, cancellation has no effect, "
            "even while the server is creating the ZIP."
        ),
        responses={
            200: STATUS_RESPONSE,
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": UNKNOWN_JOB},
        },
    )
    async def post_cancel(request: Request, job_id: str, marker: Marker, token: SessionCookie = None) -> dict[str, Any]:
        _, jobs = _parts(request)
        job = _job(request, token, job_id)
        jobs.cancel(job)
        return jobs.status(job)

    @app.get("/ui.json", include_in_schema=False)
    async def ui_info() -> JSONResponse:
        return JSONResponse(
            {"core": mg.__version__, "web": __version__, "max_files": settings.max_files},
            headers={"Cache-Control": "no-store"},
        )

    static = Path(__file__).with_name("static")
    if (static / "index.html").is_file():

        @app.get("/", include_in_schema=False)
        async def home() -> FileResponse:
            return FileResponse(
                static / "index.html",
                headers={
                    "Cache-Control": "no-cache",
                    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; "
                    "frame-ancestors 'none'; form-action 'none'",
                    "Referrer-Policy": "no-referrer",
                },
            )

        app.mount("/", StaticFiles(directory=static), name="ui")

    return app


async def _handle_api_error(request: Request, error: Exception) -> JSONResponse:
    if not isinstance(error, ApiError):
        raise error
    return _reject(error)


async def _handle_http_error(request: Request, error: Exception) -> Response:
    """Answer like FastAPI does, except for an upload that the disk could not take in.

    The multipart parser spools the file before the route runs. When the disk refuses that, FastAPI answers
    400 with the original error as the cause. A form that is broken keeps its 400.
    """
    if not isinstance(error, HTTPException):
        raise error
    if error.status_code == 400 and request.url.path == FILES and _out_of_space(error):
        return _reject(ApiError(507, "not_enough_space", DISK_FULL))
    return await http_exception_handler(request, cast("Any", error))


def _out_of_space(error: BaseException | None) -> bool:
    """Tell whether an error was caused, directly or not, by a write that the disk refused."""
    while error is not None:
        if isinstance(error, OSError) and error.errno in FULL_DISK:
            return True
        error = error.__cause__
    return False


def _session_required(app: FastAPI) -> Callable[[], dict[str, Any]]:
    """Describe the session cookie as required for every operation except the one that opens it.

    The server still answers 403 to a request without the cookie; only the schema marks it required.
    """
    build = app.openapi

    def openapi() -> dict[str, Any]:
        schema = app.openapi_schema or build()
        for path, operations in schema["paths"].items():
            for method, operation in operations.items():
                if (method, path) in PUBLIC:
                    continue
                for parameter in operation.get("parameters", []):
                    if parameter["in"] == "cookie":
                        parameter["required"] = True
        return schema

    return openapi


def _reject(error: ApiError) -> JSONResponse:
    return JSONResponse({"code": error.code, "message": error.message}, status_code=error.status)


def _gate(scope: Scope) -> ApiError | None:
    """Refuse other host names, other web pages, and POST requests without the marker header."""
    headers = Headers(scope=scope)
    host = headers.get("host", "")
    if not _loopback(host):
        return ApiError(400, "invalid_host", "Reach Matchering Web by 127.0.0.1, localhost, or [::1]")
    origin = headers.get("origin")
    if origin is not None and origin != f"{scope['scheme']}://{host}":
        return ApiError(403, "origin_not_allowed", "Only the Matchering Web page itself may call this API")
    if scope["method"] == "POST" and headers.get(MARKER) != "1":
        return ApiError(403, "marker_required", "Send the X-Matchering: 1 header with every POST request")
    return None


def _loopback(host: str) -> bool:
    if not host or any(char in host for char in "@/\\?#"):
        return False
    try:
        parts = urlsplit("//" + host)
        return parts.hostname in LOOPBACK_HOSTS and (parts.port is None or parts.port > 0)
    except ValueError:
        return False


def _parts(request: Request) -> tuple[Storage, JobManager]:
    return request.app.state.storage, request.app.state.jobs


def _session(storage: Storage, token: str | None) -> Session:
    session = storage.session(token)
    if session is None:
        raise ApiError(403, "session_required", SESSION_REQUIRED)
    return session


def _job(request: Request, token: str | None, job_id: str) -> Job:
    storage, jobs = _parts(request)
    job = jobs.lookup(_session(storage, token), job_id)
    if job is None:
        raise ApiError(404, "unknown_job", UNKNOWN_JOB)
    return job


async def _chunks(handle: BinaryIO) -> AsyncGenerator[bytes, None]:
    try:
        while chunk := await run_in_threadpool(handle.read, DOWNLOAD_CHUNK):
            yield chunk
    finally:
        # Also closes when the client leaves in the middle of the download
        handle.close()


class Download(StreamingResponse):
    """One stored file sent in pieces, closed as soon as the sending is over.

    On Windows a cleanup cannot remove a file that is still open, so a client that leaves
    must not keep the server waiting for its garbage collector.
    """

    def __init__(self, source: AsyncGenerator[bytes, None], **options: Any) -> None:
        super().__init__(source, **options)
        self._source = source

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._source.aclose()


def _attachment(filename: str) -> str:
    plain = filename.encode("ascii", "ignore").decode("ascii").replace('"', "") or "master.wav"
    return f"attachment; filename=\"{plain}\"; filename*=utf-8''{quote(filename)}"
