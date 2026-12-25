# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The local HTTP API and the lifetime of the server."""

import logging
import math
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Literal, cast
from urllib.parse import quote, urlsplit

import matchering as mg
from fastapi import Body, Cookie, FastAPI, File, Header, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, WithJsonSchema, field_validator, model_validator
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from . import LOG_FORMAT, __version__
from .jobs import (
    NO_GRAPH,
    Conflict,
    Gone,
    Job,
    JobManager,
    JobStage,
    Mastering,
    NotReady,
    Stage,
    State,
    Unknown,
)
from .settings import MB, Settings
from .storage import (
    DISK_FULL,
    FULL_DISK,
    PROFILE_FORMAT,
    ProfileFile,
    Rejected,
    Session,
    Storage,
    Track,
    library_text,
    shown,
)

API = "/api/v1"
FILES = f"{API}/files"
COOKIE = "matchering_session"
MARKER = "X-Matchering"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# Room around the file for the multipart boundary and the headers of its part
FORM_MARGIN = 64 * 1024
DOWNLOAD_CHUNK = 64 * 1024
SESSION_REQUIRED = "Call POST /api/v1/session first and send its cookie"
UNKNOWN_FILE = "The mix or reference is missing or has expired. Upload it again."
UNKNOWN_JOB = "Unknown job"
UNKNOWN_OUTPUT = "This output does not exist or is not ready yet"
UNKNOWN_MIX = "This mix is not part of the job"
MIX_NOT_READY = "Details are available only for completed mixes."
ONE_SIDE = "Send either reference_ids or profile_id, but not both."
NO_NULL = "Omit optional fields instead of sending null."
KEY_CONFLICT = "This key was already used for a different request."
# The fields of the job request that may be left out
OPTIONAL = frozenset({"reference_ids", "profile_id", "settings"})
FORBIDDEN = {"description": "No or expired session cookie, a foreign Origin, or a missing X-Matchering header"}
# What a link hands out: every kind of output that is not a WAV
MEDIA = {"zip": "application/zip", "report": "application/json", "profile": "application/json"}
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


class ProfileInfo(BaseModel):
    """A stored reference profile that jobs can use in place of reference tracks."""

    file_id: str
    name: str = Field(description="The sent file name, for display only")
    size: int = Field(description="File size in bytes")
    format: str = Field(description="Always MGPROFILE")
    sample_rate: int = Field(description="Sample rate that the references were analyzed at, in Hz")
    fft_size: int = Field(description="Length of the FFT window that the references were analyzed with, in samples")
    reference_count: int = Field(description="How many reference tracks the profile blends")


class JobSettings(BaseModel):
    """How every mix of a job is mastered. Leave out what you do not change."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    eq_strength: Annotated[float, Field(strict=True, ge=0, le=1)] = Field(
        default=1.0,
        description="Share of the reference EQ to apply, from 0 to 1. 0 keeps the level matching and bypasses the EQ",
    )
    dither: StrictBool = Field(default=True, description="Add dither to both PCM masters and both PCM previews")
    float32: StrictBool = Field(
        default=False,
        description="Also write a 32-bit float WAV without limiter and normalization, as `wav32`. "
        "Its peaks may exceed full scale",
    )


class JobRequest(BaseModel):
    """Each mix gets masters in two bit depths, or three with a float one, from the same references or one profile."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            # Whole requests, as a client sends them: with reference tracks, or with a profile and settings
            "examples": [
                {"target_ids": ["mix1", "mix2", "mix3"], "reference_ids": ["ref1", "ref2"]},
                {
                    "target_ids": ["mix1", "mix2"],
                    "profile_id": "p1",
                    "settings": {"eq_strength": 0.65, "dither": False, "float32": True},
                },
            ],
            # The right side of a job is one of the two, which the server checks as well
            "oneOf": [{"required": ["reference_ids"]}, {"required": ["profile_id"]}],
        },
    )

    target_ids: list[str] = Field(
        min_length=1,
        description="Uploaded mixes, in the order to master them. Each file ID appears once",
        json_schema_extra={"uniqueItems": True},
    )
    reference_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Reference tracks of audio, blended with equal weights. Each file ID appears once. "
        "Send either this list or `profile_id`",
        json_schema_extra={"uniqueItems": True},
    )
    profile_id: str | None = Field(
        default=None,
        description="An uploaded .mgprofile, in place of `reference_ids`. Its references are blended with the two sets "
        "of weights that the profile was made with",
    )
    settings: JobSettings | None = Field(
        default=None, description="How to master every mix. What you leave out gets its default"
    )

    @field_validator("reference_ids", "profile_id", "settings", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError(NO_NULL)
        return value

    @field_validator("target_ids", "reference_ids")
    @classmethod
    def _once(cls, ids: list[str] | None) -> list[str] | None:
        if ids is not None and len(set(ids)) != len(ids):
            raise ValueError("Each file ID can appear only once per list.")
        return ids

    @model_validator(mode="after")
    def _one_side(self) -> "JobRequest":
        if (self.reference_ids is None) == (self.profile_id is None):
            raise ValueError(ONE_SIDE)
        return self


class JobAccepted(BaseModel):
    """A job that the queue has taken."""

    job_id: str
    state: State


class ItemError(BaseModel):
    """Why a mix has no master."""

    code: int | None = Field(default=None, description="Matchering error code; absent when the cause is unknown")
    message: str


class Loudness(BaseModel):
    """Integrated loudness and true peak of one track: what `before` and `after` of the Details hold."""

    integrated_lufs: float | None = Field(
        description="Integrated loudness in LUFS. `null` for a track shorter than 400 ms or too quiet to pass the gate"
    )
    true_peak_db: float | None = Field(description="True peak in dBTP. `null` for digital silence")


# A measurement travels as a plain dictionary: it keeps its `null` where the answer leaves absent fields out
Measured = Annotated[dict[str, float | None], WithJsonSchema(Loudness.model_json_schema(), mode="serialization")]


class TrackDetails(BaseModel):
    """The request to measure one finished mix, and how far it is."""

    state: Literal["queued", "running", "done", "failed"]
    before: Measured | None = Field(default=None, description="The whole mix, the way the library prepared it")
    after: Measured | None = Field(default=None, description="The WAV master with 24 bits")
    error: str | None = Field(default=None, description="What could not be delivered. Only when the state is failed")


class Item(BaseModel):
    """One mix of a job."""

    target_id: str
    state: ItemState
    stage: Stage | None = Field(default=None, description="Stage the library is in; only while the mix runs")
    error: ItemError | None = Field(default=None, description="Only when the state is failed")
    warnings: list[int] | None = Field(
        default=None,
        description="Distinct warning codes for this mix. Only present on a finished master with one or more warnings.",
        min_length=1,
        json_schema_extra={"uniqueItems": True},
    )
    wav16: str | None = Field(default=None, description="Link to the 16-bit WAV master")
    wav24: str | None = Field(default=None, description="Link to the 24-bit WAV master")
    wav32: str | None = Field(
        default=None, description="Link to the 32-bit float WAV without limiter; only when the job asked for it"
    )
    preview_target: str | None = Field(default=None, description="Link to the WAV preview of the mix")
    preview_result: str | None = Field(default=None, description="Link to the WAV preview of the master")
    report: str | None = Field(
        default=None,
        description="Link to a JSON file with the EQ curve and the limiter reduction of this mix. "
        "Missing when the graph could not be saved",
    )
    details: TrackDetails | None = Field(
        default=None, description="Loudness before and after. Only after a request for the Details of this mix"
    )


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
    settings: JobSettings = Field(
        description="How every mix of the job is mastered, with the defaults of what the request left out"
    )
    error: JobError | None = Field(
        default=None,
        description="Why the job stopped as a whole, or why it has no ZIP; a mix keeps its own error. "
        "A reference that fails is named here, except in a job with one mix and one reference, "
        "where the library reports it on the mix",
    )
    zip: str | None = Field(
        default=None,
        description="ZIP with the 16-bit and 24-bit masters of each completed mix, and with the float master "
        "when the job asked for it. Available only for jobs with multiple mixes, after the server "
        "successfully creates the archive",
    )
    profile: str | None = Field(
        default=None,
        description="Link to the reference profile of the job's own reference tracks, as an .mgprofile file. "
        "For a job with several files it comes with the first finished mix, for a single pair only after a "
        "request for Details. A profile that the job took from the client is not given out",
    )
    expires_at: datetime | None = Field(default=None, description="Until when the results can be downloaded, in UTC")


def _links(job: str, first: int, float32: bool = False, graph: bool = True) -> dict[str, str]:
    names = ["wav16", "wav24", *(("wav32",) if float32 else ()), "preview_target", "preview_result"]
    if graph:
        names.append("report")
    return {name: f"/api/v1/jobs/{job}/files/o{number}" for number, name in enumerate(names, start=first)}


def _example(summary: str, **status: object) -> dict[str, object]:
    return {"summary": summary, "value": {"job_id": "j1", **status}}


_QUEUED = [{"target_id": f"mix{number}", "state": "queued"} for number in (1, 2, 3)]
_CANCELLED = [{"target_id": f"mix{number}", "state": "cancelled"} for number in (1, 2, 3)]
_SETTINGS = {"eq_strength": 1.0, "dither": True, "float32": False}
_WITH_FLOAT = {"eq_strength": 0.65, "dither": False, "float32": True}
_FAILED = {"target_id": "mix2", "state": "failed", "error": {"code": 4005, "message": library_text(4005)}}
_LOUD = {
    "before": {"integrated_lufs": -18.4, "true_peak_db": -4.7},
    "after": {"integrated_lufs": -12.9, "true_peak_db": -0.3},
}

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
        settings=_SETTINGS,
        items=_QUEUED,
    ),
    "mastering": _example(
        "The second mix is being mastered, the first can be downloaded",
        state="running",
        stage="mastering",
        settings=_SETTINGS,
        items=[
            {"target_id": "mix1", "state": "done", "warnings": [3001, 3005], **_links("j1", 1)},
            {"target_id": "mix2", "state": "running", "stage": "matching_eq"},
            {"target_id": "mix3", "state": "queued"},
        ],
    ),
    "partial": _example(
        "One mix failed, the others can be downloaded",
        state="partial",
        settings=_WITH_FLOAT,
        items=[
            {"target_id": "mix1", "state": "done", **_links("j1", 1, float32=True)},
            _FAILED,
            {"target_id": "mix3", "state": "done", **_links("j1", 7, float32=True)},
        ],
        zip="/api/v1/jobs/j1/files/z1",
        profile="/api/v1/jobs/j1/files/p1",
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
    "reference failed": _example(
        "A reference cannot be analyzed, so no mix is mastered",
        state="failed",
        settings=_SETTINGS,
        items=_CANCELLED,
        error={"code": 4109, "message": library_text(4109), "reference_id": "ref2"},
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
}
STATUS_RESPONSE = {
    "description": "The job while it runs and after it ended",
    "content": {"application/json": {"examples": STATUS_EXAMPLES}},
}
# The answers of one request for Details, from its place in the queue to a partial failure
DETAILS_EXAMPLES = {
    "queued": _example(
        "The measurements wait in the queue behind other work",
        state="done",
        settings=_SETTINGS,
        items=[
            {"target_id": "mix1", "state": "done", **_links("j1", 1), "details": {"state": "queued"}},
            {"target_id": "mix2", "state": "done", **_links("j1", 6)},
        ],
        zip="/api/v1/jobs/j1/files/z1",
        profile="/api/v1/jobs/j1/files/p1",
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
    "done": _example(
        "The mix is measured, and the profile of a single pair is ready",
        state="done",
        settings=_SETTINGS,
        items=[{"target_id": "mix1", "state": "done", **_links("j1", 1), "details": {"state": "done", **_LOUD}}],
        profile="/api/v1/jobs/j1/files/p1",
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
    "failed": _example(
        "The mix is measured, but its EQ graph could not be saved",
        state="done",
        settings=_SETTINGS,
        items=[
            {
                "target_id": "mix1",
                "state": "done",
                **_links("j1", 1, graph=False),
                "details": {"state": "failed", **_LOUD, "error": NO_GRAPH},
            }
        ],
        profile="/api/v1/jobs/j1/files/p1",
        expires_at="2026-12-22T14:37:48.420154Z",
    ),
}
DETAILS_SCHEMA = {"$ref": "#/components/schemas/JobStatus"}
WAITING = {
    "description": "The request waits in the queue or runs now. Ask again, or poll the job",
    "content": {"application/json": {"schema": DETAILS_SCHEMA, "examples": {"queued": DETAILS_EXAMPLES["queued"]}}},
}
SETTLED = {
    "description": "The request was handled before, to its end or to a failure. This is its result",
    "content": {
        "application/json": {
            "schema": DETAILS_SCHEMA,
            "examples": {name: DETAILS_EXAMPLES[name] for name in ("done", "failed")},
        }
    },
}


class LocalOnly:
    """Keep other web pages and other host names away from the local API.

    A Matchering Box on a trusted network also answers to the one address that MGW_ALLOWED_HOST names.
    """

    def __init__(self, app: ASGIApp, allowed_host: str | None = None) -> None:
        self.app = app
        self.allowed_host = allowed_host

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            error = _gate(scope, self.allowed_host)
            if error is not None:
                await _reject(error)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(settings: Settings | None = None, *, installation: Literal["python", "docker"] | None = None) -> FastAPI:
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
            "and two previews per completed mix, a 32-bit float master when the job asked for one, and the EQ "
            "graph of each mix. For multiple mixes, the server also tries to create a ZIP. A job may take an "
            "uploaded reference profile in place of reference tracks. Ask for the Details of a finished mix to "
            "learn its loudness. Uploads and results expire after the configured retention period."
        ),
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        max_body_size=settings.max_upload_bytes + FORM_MARGIN,
    )
    app.add_middleware(LocalOnly, allowed_host=settings.allowed_host)
    app.add_exception_handler(ApiError, _handle_api_error)
    app.add_exception_handler(HTTPException, _handle_http_error)
    app.add_exception_handler(RequestValidationError, _handle_invalid_request)
    app.openapi = _adjusted(app)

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
        response_model=FileInfo | ProfileInfo,
        form_limits={"max_files": 1, "max_fields": 0},
        summary="Upload one track or one reference profile",
        description=(
            "Send one local file in the `file` field of a multipart form: an audio file, or a reference profile "
            "with the extension `.mgprofile`. The server checks and stores it, and several jobs may use it. "
            "Nothing is mastered by an upload. A profile is read by the library before it gets an ID, so the "
            "answer is a profile or an error of the library: 4107 when the file is damaged or is not a profile, "
            f"4108 when it was made for another sample rate or FFT size. A profile may hold up to "
            f"{settings.max_profile_references} references and take up to {shown(settings.max_profile_bytes)}."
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
                "description": "Malformed request, or a file that the server does not keep (the code says why). "
                "For a profile, the code is the one of the library as text",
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
        file: Annotated[UploadFile, File(description="One local audio file, or one .mgprofile file")],
        marker: Marker,
        token: SessionCookie = None,
    ) -> FileInfo | ProfileInfo:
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
        if isinstance(record, ProfileFile):
            return ProfileInfo(
                file_id=record.file_id,
                name=record.name,
                size=record.size,
                format=PROFILE_FORMAT,
                sample_rate=record.info.sample_rate,
                fft_size=record.info.fft_size,
                reference_count=record.info.reference_count,
            )
        assert isinstance(record, Track)
        return FileInfo(file_id=record.file_id, name=record.name, size=record.size, **asdict(record.meta))

    @app.post(
        f"{FILES}/check",
        summary="Check which uploads can still be used",
        description=(
            "Returns the IDs still available in this session, in request order. "
            "Checking neither starts a job nor extends the lifetime of an upload."
        ),
        responses={403: {"model": Error} | FORBIDDEN},
    )
    async def check_files(
        request: Request,
        file_ids: Annotated[list[str], Body(embed=True, min_length=1, max_length=settings.max_files)],
        marker: Marker,
        token: SessionCookie = None,
    ) -> list[str]:
        storage, _ = _parts(request)
        return storage.available(_session(storage, token), file_ids)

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
            "returns the original job even if disk space has run out. Reusing the key with a different request "
            "returns HTTP 409. "
            "The right side is either `reference_ids` or one uploaded `profile_id`: a profile counts as one "
            "reference here. Reference tracks of audio are blended with equal weights. An uploaded profile "
            "keeps the two sets of weights it was made with, one for the level and one for the EQ. "
            "`settings` hold for every mix of the job; what you leave out gets its default. "
            "Retrying with the defaults spelled out is the same request, another setting is HTTP 409."
        ),
        responses={
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": UNKNOWN_FILE},
            409: {
                "model": Error,
                "description": "The key was already used in this session for other files, another order, "
                "another profile, or other settings",
            },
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
        mastering = Mastering(**body.settings.model_dump()) if body.settings is not None else None
        try:
            job = jobs.submit(session, body.target_ids, body.reference_ids or [], key, body.profile_id, mastering)
        except Conflict as error:
            raise ApiError(409, "idempotency_conflict", KEY_CONFLICT) from error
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
            "a Matchering error code and message when the library has one. "
            "A done item also links its EQ graph as `report`, and `wav32` when the job asked for a float master. "
            "Optional `warnings` flag possible clipping (3001), prior limiting (3002), resampling (3003), "
            "lossy audio (3004) or noise from stereo widening (3005). They do not block downloads. "
            "The answer names the `settings` of the job, and links the reference `profile` once it is ready."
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
        summary="Download a WAV, a ZIP, a report, or a profile",
        description=(
            "Use a link from the job status to download a file. Each completed mix has four WAV links, "
            "`wav16`, `wav24`, `preview_target`, and `preview_result`, even while the next mix is running, "
            "and a fifth one, `wav32`, when the job asked for a float master. "
            "`report` is a JSON file with the `eq` and the `limiter` of the mix, as the library reports them. "
            "`profile` is the reference profile as an `.mgprofile` file: read it with `mg.Profile.load`, "
            "or pass its path to `mg.process`. Download the ZIP only if the job status includes a `zip` link."
        ),
        responses={
            200: {
                "description": "The whole WAV file, the ZIP with every master of every done mix, "
                "the EQ graph of one mix as JSON, or the reference profile",
                "content": {
                    "audio/wav": {"schema": {"type": "string"}},
                    "application/zip": {"schema": {"type": "string"}},
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "description": "A report with `eq` and `limiter`, or a reference profile "
                            "as the library saves it",
                        }
                    },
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
            media_type=MEDIA.get(output.kind, "audio/wav"),
            headers={"Content-Disposition": _attachment(output.filename), "Content-Length": str(size)},
        )

    @app.post(
        f"{API}/jobs/{{job_id}}/items/{{target_id}}/details",
        response_model=JobStatus,
        response_model_exclude_none=True,
        summary="Ask for the Details of one finished mix",
        description=(
            "Send this without a body for a mix whose state is done. The server measures the loudness of the "
            "whole mix and of its 24-bit WAV, and puts both into `details` of that mix. For a single mix with "
            "a single reference it also makes the reference profile, which the job then links as `profile`. "
            "The work waits in the queue behind whatever was queued before it. The first answer is a 202 with "
            "`details.state` set to `queued`: poll the job from then on. Nothing is mastered again, and the "
            "state of the job, its links, and its expiry stay as they are. "
            "One mix is measured once: asking again, from a second tab or after a lost answer, returns the "
            "same request with 202 while it waits or runs, or its result with 200."
        ),
        responses={
            202: WAITING,
            200: SETTLED,
            403: {"model": Error} | FORBIDDEN,
            404: {"model": Error, "description": UNKNOWN_MIX},
            409: {"model": Error, "description": MIX_NOT_READY},
        },
    )
    async def post_details(
        request: Request, job_id: str, target_id: str, marker: Marker, token: SessionCookie = None
    ) -> JSONResponse:
        _, jobs = _parts(request)
        job = _job(request, token, job_id)
        try:
            shown, state = jobs.details(job, target_id)
        except Gone as error:
            # The job ran out of time on its way to the queue: the same answer as for any job that is gone
            raise ApiError(404, "unknown_job", UNKNOWN_JOB) from error
        except Unknown as error:
            raise ApiError(404, "unknown_mix", UNKNOWN_MIX) from error
        except NotReady as error:
            raise ApiError(409, "mix_not_ready", MIX_NOT_READY) from error
        # The code comes from the same look at the job as the body, whatever the request did in between
        return _answered(shown, 202 if state in (State.QUEUED, State.RUNNING) else 200)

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
            {"core": mg.__version__, "web": __version__, "max_files": settings.max_files, "installation": installation},
            headers={"Cache-Control": "no-store"},
        )

    static = Path(__file__).with_name("static")
    if (static / "index.html").is_file():

        @app.get("/index.html", include_in_schema=False)
        @app.get("/", include_in_schema=False)
        async def home() -> FileResponse:
            return FileResponse(
                static / "index.html",
                headers={
                    "Cache-Control": "no-cache",
                    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; "
                    "frame-ancestors 'none'; form-action 'none'; "
                    "connect-src 'self' https://api.github.com/repos/sergree/matchering-web/releases/latest",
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


async def _handle_invalid_request(request: Request, error: Exception) -> JSONResponse:
    """Answer like FastAPI does, except that the numbers JSON does not have turn into text.

    FastAPI sends the input back with every error. A client that sent NaN or Infinity would get an answer
    that is no JSON, because the serializer of Starlette refuses those numbers.
    """
    if not isinstance(error, RequestValidationError):
        raise error
    return JSONResponse({"detail": jsonable_encoder(_finite(error.errors()))}, status_code=422)


def _finite(value: object) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def _answered(shown: dict[str, object], code: int) -> JSONResponse:
    """One look at a job, the way every operation returns it, under the code that goes with what it shows."""
    body = JobStatus.model_validate(shown).model_dump(mode="json", exclude_none=True)
    return JSONResponse(body, status_code=code)


def _out_of_space(error: BaseException | None) -> bool:
    """Tell whether an error was caused, directly or not, by a write that the disk refused."""
    while error is not None:
        if isinstance(error, OSError) and error.errno in FULL_DISK:
            return True
        error = error.__cause__
    return False


def _adjusted(app: FastAPI) -> Callable[[], dict[str, Any]]:
    """Say in the schema what the server does, where the types alone would say less.

    The session cookie is described as required for every operation except the one that opens it, while
    the server still answers 403 to a request without the cookie. The fields of the job request that may be
    left out refuse null, although their type allows it for the sake of the default.
    """
    build = app.openapi

    def openapi() -> dict[str, Any]:
        schema = deepcopy(app.openapi_schema or build())
        for path, operations in schema["paths"].items():
            for method, operation in operations.items():
                if (method, path) in PUBLIC:
                    continue
                for parameter in operation.get("parameters", []):
                    if parameter["in"] == "cookie":
                        parameter["required"] = True
        request = schema["components"]["schemas"]["JobRequest"]["properties"]
        for name in OPTIONAL:
            field = request[name]
            # The kind of the field takes the place of its optional kind. All the rest stays as it was,
            # only the default of null goes: a field that may be left out is not one that may be null.
            request[name] = {
                **{key: value for key, value in field.items() if key not in ("anyOf", "default")},
                **field["anyOf"][0],
            }
        return schema

    return openapi


def _reject(error: ApiError) -> JSONResponse:
    return JSONResponse({"code": error.code, "message": error.message}, status_code=error.status)


def _gate(scope: Scope, allowed_host: str | None = None) -> ApiError | None:
    """Refuse other host names, other web pages, and POST requests without the marker header."""
    headers = Headers(scope=scope)
    host = headers.get("host", "")
    # A browser drops an explicit :80 from an HTTP URL. A script may keep it.
    address = host.lower()
    implicit_port = scope["scheme"] == "http" and f"{address}:80" == allowed_host
    if not _loopback(host) and address != allowed_host and not implicit_port:
        local = "Reach Matchering Web by 127.0.0.1, localhost, or [::1]"
        return ApiError(400, "invalid_host", local if allowed_host is None else f"{local}, or by {allowed_host}")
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
