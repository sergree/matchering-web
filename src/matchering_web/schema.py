# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Request and response models and examples for the Local API."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, WithJsonSchema, field_validator, model_validator

from .jobs import NO_GRAPH, JobStage, Stage, State
from .storage import library_text

ONE_SIDE = "Send either reference_ids or profile_id, but not both."
NO_NULL = "Omit optional fields instead of sending null."
ItemState = Literal["queued", "running", "done", "failed", "cancelled"]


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

# Follow three mixes through one job. Use Core's messages to keep the examples in sync.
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
