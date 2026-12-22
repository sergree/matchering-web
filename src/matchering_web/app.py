# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The local HTTP API and the lifetime of the server."""

import logging
import os
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any, BinaryIO, Literal
from urllib.parse import quote, urlsplit

from fastapi import Cookie, FastAPI, File, Header, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .jobs import Conflict, Job, JobManager, Stage, State
from .settings import MB, Settings
from .storage import Rejected, Session, Storage

API = "/api/v1"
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
    """One mix and one reference by their file IDs."""

    model_config = ConfigDict(extra="forbid")

    target_ids: list[str] = Field(min_length=1, max_length=1, description="Exactly one uploaded mix")
    reference_ids: list[str] = Field(min_length=1, max_length=1, description="Exactly one uploaded reference")


class JobAccepted(BaseModel):
    """A job that the queue has taken."""

    job_id: str
    state: State


class ItemError(BaseModel):
    """Why a track has no master."""

    code: int | None = Field(default=None, description="Matchering error code; absent when the cause is unknown")
    message: str


class Item(BaseModel):
    """One track of a job."""

    target_id: str
    state: ItemState
    stage: Stage | None = Field(default=None, description="Stage the library is in; only while the track runs")
    error: ItemError | None = Field(default=None, description="Only when the state is failed")
    wav16: str | None = Field(default=None, description="Link to the 16-bit WAV master")
    wav24: str | None = Field(default=None, description="Link to the 24-bit WAV master")
    preview_target: str | None = Field(default=None, description="Link to the WAV preview of the mix")
    preview_result: str | None = Field(default=None, description="Link to the WAV preview of the master")


class JobStatus(BaseModel):
    """What the server knows about a job."""

    job_id: str
    state: State
    items: list[Item] = Field(description="One item per mix, in the order of the request")
    expires_at: datetime | None = Field(default=None, description="Until when the results can be downloaded, in UTC")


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
        summary="Local API that masters a mix using a reference track",
        description=(
            "Upload a mix and a reference, start a job, poll it, and download two masters and two previews. "
            "Nothing is mastered before the job request. "
            "Uploads and results are temporary: the server removes them after the configured time."
        ),
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        max_body_size=settings.max_upload_bytes + FORM_MARGIN,
    )
    app.add_middleware(LocalOnly)
    app.add_exception_handler(ApiError, _handle_api_error)
    app.openapi = _session_required(app)

    @app.post(
        f"{API}/session",
        response_model=SessionInfo,
        summary="Open or continue a session",
        description=(
            "Open a session or continue the one in the cookie. "
            "The response sets an HttpOnly cookie: send it with every other request."
        ),
        responses={403: {"model": Error, "description": "The X-Matchering header is missing"}},
    )
    async def post_session(request: Request, marker: Marker, token: SessionCookie = None) -> Response:
        storage, _ = _parts(request)
        session, created = storage.start_session(token)
        response = JSONResponse(SessionInfo(created=created, expires_in=settings.ttl_sec).model_dump())
        response.set_cookie(COOKIE, session.token, httponly=True, samesite="strict")
        return response

    @app.post(
        f"{API}/files",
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
                "content": {
                    "application/json": {
                        "schema": {
                            "anyOf": [
                                {"$ref": "#/components/schemas/Error"},
                                {"$ref": "#/components/schemas/HTTPValidationError"},
                            ]
                        }
                    }
                },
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
            raise ApiError(413, "file_too_large", f"The file is larger than {settings.max_upload_bytes // MB} MB")
        try:
            record = await run_in_threadpool(storage.add_file, session, file.file, file.filename)
        except Rejected as error:
            raise ApiError(422, error.code, error.message) from error
        if record is None:
            raise ApiError(403, "session_required", SESSION_REQUIRED)
        return FileInfo(file_id=record.file_id, name=record.name, size=record.size, **asdict(record.meta))

    @app.post(
        f"{API}/jobs",
        status_code=202,
        response_model=JobAccepted,
        summary="Start mastering",
        description=(
            "Start mastering a mix using a reference track. "
            "Use a new Idempotency-Key for each mastering job. Retrying the same request returns the original job. "
            "The same key with other files answers 409."
        ),
        responses={
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": UNKNOWN_FILE},
            409: {"model": Error, "description": "The key was already used for other files in this session"},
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
            job = jobs.submit(session, body.target_ids[0], body.reference_ids[0], key)
        except Conflict as error:
            raise ApiError(409, "idempotency_conflict", "This key was already used for other files") from error
        if job is None:
            raise ApiError(404, "unknown_file", UNKNOWN_FILE)
        return JobAccepted(job_id=job.job_id, state=job.state)

    @app.get(
        f"{API}/jobs/{{job_id}}",
        response_model=JobStatus,
        response_model_exclude_none=True,
        summary="Read a job",
        description=(
            "Poll a job. A running item names its stage, a done item has four links, "
            "and a failed item carries a Matchering error code and message."
        ),
        responses={403: {"model": Error} | FORBIDDEN, 404: {"model": Error, "description": UNKNOWN_JOB}},
    )
    async def get_job(request: Request, job_id: str, token: SessionCookie = None) -> dict[str, Any]:
        _, jobs = _parts(request)
        return jobs.status(_job(request, token, job_id))

    @app.get(
        f"{API}/jobs/{{job_id}}/files/{{output_id}}",
        response_class=StreamingResponse,
        summary="Download a WAV",
        description="Download a whole WAV that the job status lists. Links exist only for a done item.",
        responses={
            200: {"description": "The whole WAV file", "content": {"audio/wav": {"schema": {"type": "string"}}}},
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": "Unknown, foreign, expired, or not finished yet"},
        },
    )
    async def get_output(
        request: Request, job_id: str, output_id: str, token: SessionCookie = None
    ) -> StreamingResponse:
        storage, _ = _parts(request)
        job = _job(request, token, job_id)
        if job.state is not State.DONE:
            raise ApiError(404, "unknown_output", UNKNOWN_OUTPUT)
        try:
            handle, output = storage.open_output(job.folder, output_id)
        except KeyError as error:
            raise ApiError(404, "unknown_output", UNKNOWN_OUTPUT) from error
        size = os.fstat(handle.fileno()).st_size
        return StreamingResponse(
            _chunks(handle),
            media_type="audio/wav",
            headers={"Content-Disposition": _attachment(output.filename), "Content-Length": str(size)},
        )

    @app.post(
        f"{API}/jobs/{{job_id}}/cancel",
        response_model=JobStatus,
        response_model_exclude_none=True,
        summary="Cancel a job",
        description=(
            "Remove a queued job or stop a running one. Repeating the request is safe, "
            "and a job that has already finished does not change."
        ),
        responses={403: {"model": Error} | FORBIDDEN, 404: {"model": Error, "description": UNKNOWN_JOB}},
    )
    async def post_cancel(request: Request, job_id: str, marker: Marker, token: SessionCookie = None) -> dict[str, Any]:
        _, jobs = _parts(request)
        job = _job(request, token, job_id)
        jobs.cancel(job)
        return jobs.status(job)

    return app


async def _handle_api_error(request: Request, error: Exception) -> JSONResponse:
    if not isinstance(error, ApiError):
        raise error
    return _reject(error)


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


async def _chunks(handle: BinaryIO) -> AsyncIterator[bytes]:
    try:
        while chunk := await run_in_threadpool(handle.read, DOWNLOAD_CHUNK):
            yield chunk
    finally:
        # Also closes when the client leaves in the middle of the download
        handle.close()


def _attachment(filename: str) -> str:
    plain = filename.encode("ascii", "ignore").decode("ascii").replace('"', "") or "master.wav"
    return f"attachment; filename=\"{plain}\"; filename*=utf-8''{quote(filename)}"
