# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Who may call the API, what it refuses, and what it keeps."""

import struct

import pytest
from fastapi.testclient import TestClient

from matchering_web.app import API, COOKIE
from matchering_web.settings import LONGEST_TRACK_SEC, MB, Settings

from .helpers import (
    BASE,
    KEYED,
    MARKER,
    RATE,
    Server,
    chunk,
    multipart,
    parts_of,
    rf64,
    streamed_post,
    wav_bytes,
    wave,
)

GATE = [
    ("post", {"X-Matchering": "1", "Host": "evil.com"}, 400, "invalid_host"),
    ("post", {"X-Matchering": "1", "Host": "127.0.0.1.evil.com"}, 400, "invalid_host"),
    ("post", {"X-Matchering": "1", "Origin": "https://evil.com"}, 403, "origin_not_allowed"),
    ("post", {"X-Matchering": "1", "Origin": "null"}, 403, "origin_not_allowed"),
    ("get", {"Origin": "http://evil.com"}, 403, "origin_not_allowed"),
    ("post", {}, 403, "marker_required"),
    ("post", {"X-Matchering": "yes"}, 403, "marker_required"),
]
UNKEPT = [
    ("notes.txt", b"thank you for the music " * 200, "not_audio"),
    ("empty.wav", b"", "not_audio"),
    ("silent.wav", wav_bytes(0, seed=4), "empty"),
    ("cut.wav", wav_bytes(4, seed=5)[:-4410], "truncated"),
    ("quad.wav", wav_bytes(1, seed=1, channels=4), "too_many_channels"),
    ("long.wav", wav_bytes(31, seed=2, rate=8000), "too_long"),
    ("wide.wav", wav_bytes(5, seed=3, channels=2), "decoded_too_large"),
]
FMT, DATA, _ = parts_of(wav_bytes(1, seed=6, channels=2))
TAG = chunk(b"LIST", b"INFOISFT" + struct.pack("<I", 5) + b"abcde")
# Whole files: service chunks before and after the audio, odd sizes, sizes left open, RF64
WHOLE = [
    wave(b"RIFF", [FMT, DATA]),
    wave(b"RIFF", [chunk(b"junk", b"abc"), TAG, FMT, DATA]),
    wave(b"RIFF", [FMT, DATA, chunk(b"LIST", b"INFOICMT" + struct.pack("<I", 3) + b"hey")]),
    wave(b"RIFF", [FMT, DATA], size=0),
    wave(b"RIFF", [FMT, b"data" + struct.pack("<I", 0xFFFFFFFF) + DATA[8:]]),
    rf64(FMT, DATA, RATE),
]
# Files shorter than their own header says: cut audio, a larger data size, a larger RIFF size, a cut tail
CUT = [
    wave(b"RIFF", [FMT, DATA])[:-1000],
    wave(b"RIFF", [FMT, b"data" + struct.pack("<I", len(DATA) + 8) + DATA[8:]]),
    wave(b"RIFF", [FMT, DATA], size=len(DATA) * 10),
    wave(b"RIFF", [FMT, DATA, chunk(b"LIST", b"x" * 200)])[:-150],
    rf64(FMT, DATA, RATE)[:-2000],
]
INVALID_JOBS = [
    {"target_ids": [], "reference_ids": ["t"]},
    {"target_ids": ["t"], "reference_ids": []},
    {"target_ids": ["t", "u"], "reference_ids": ["r"]},
    {"target_ids": ["t"], "reference_ids": ["r", "s"]},
    {"target_ids": "t", "reference_ids": ["r"]},
    {"target_ids": [1], "reference_ids": ["r"]},
    {"target_ids": ["t"], "reference_ids": ["r"], "profile_id": "p"},
    {},
]
OPERATIONS = {
    ("post", "/api/v1/session"),
    ("post", "/api/v1/files"),
    ("post", "/api/v1/jobs"),
    ("get", "/api/v1/jobs/{job_id}"),
    ("get", "/api/v1/jobs/{job_id}/files/{output_id}"),
    ("post", "/api/v1/jobs/{job_id}/cancel"),
}


def stored(server: Server) -> list[str]:
    return sorted(path.name for path in server.data.joinpath("files").iterdir())


def upload(server: Server, name: str, data: bytes):
    return server.client.post(f"{API}/files", headers=MARKER, files={"file": (name, data, "audio/wav")})


@pytest.mark.parametrize(("method", "headers", "status", "code"), GATE)
def test_gate_closes_for_other_hosts_pages_and_unmarked_posts(
    server: Server, method: str, headers: dict[str, str], status: int, code: str
) -> None:
    path = f"{API}/jobs/any" if method == "get" else f"{API}/session"
    response = getattr(server.client, method)(path, headers=headers)
    assert (response.status_code, list(response.json()), response.json()["code"]) == (status, ["code", "message"], code)


@pytest.mark.parametrize("host", ["127.0.0.1:8360", "localhost:8360", "[::1]:8360"])
def test_gate_lets_its_own_page_and_scripts_without_origin_in(server: Server, host: str) -> None:
    headers = {**MARKER, "Host": host}
    page = server.client.post(f"{API}/session", headers=headers | {"Origin": f"http://{host}"})
    script = server.client.post(f"{API}/session", headers=headers)
    assert (page.status_code, script.status_code) == (200, 200)


def test_the_session_lives_in_an_httponly_cookie(server: Server) -> None:
    fresh = TestClient(server.app, base_url=BASE)
    response = fresh.post(f"{API}/session", headers=MARKER)
    assert response.json() == {"created": True, "expires_in": 600}
    assert response.headers["set-cookie"].startswith(f"{COOKIE}=")
    assert response.headers["set-cookie"].endswith("; HttpOnly; Path=/; SameSite=strict")
    assert fresh.post(f"{API}/session", headers=MARKER).json() == {"created": False, "expires_in": 600}
    # A client that lost its cookie has to start over, whatever it asks for
    lost = TestClient(server.app, base_url=BASE)
    small = wav_bytes(4, seed=6)
    assert lost.get(f"{API}/jobs/any", headers=MARKER).json() == refused()
    upload = lost.post(f"{API}/files", headers=MARKER, files={"file": ("mix.wav", small, "audio/wav")})
    body = {"target_ids": ["t"], "reference_ids": ["r"]}
    job = lost.post(f"{API}/jobs", headers=KEYED, json=body)
    assert (upload.status_code, upload.json()) == (403, refused())
    assert (job.status_code, job.json()) == (403, refused())
    # A made-up cookie is worth as much as none
    forged = TestClient(server.app, base_url=BASE)
    forged.cookies.set(COOKIE, "not-a-token")
    assert forged.get(f"{API}/jobs/any", headers=MARKER).json() == refused()
    # Only the two real sessions exist, and none of the refused clients stored anything
    assert len(server.storage) == 2 and stored(server) == []


def refused() -> dict[str, str]:
    return {"code": "session_required", "message": "Call POST /api/v1/session first and send its cookie"}


def test_a_stranger_gets_one_answer_for_unknown_and_foreign_ids(server: Server) -> None:
    own = server.api
    target = own.upload("mix.wav", wav_bytes(4, seed=1))
    reference = own.upload("reference.wav", wav_bytes(4, seed=2))
    job_id = own.start(target["file_id"], reference["file_id"])["job_id"]
    stranger = TestClient(server.app, base_url=BASE)
    stranger.post(f"{API}/session", headers=MARKER)
    unknown = {"code": "unknown_job", "message": "Unknown job"}
    assert stranger.get(f"{API}/jobs/missing").json() == unknown
    assert stranger.get(f"{API}/jobs/{job_id}").json() == unknown
    assert stranger.post(f"{API}/jobs/{job_id}/cancel", headers=MARKER).json() == unknown
    body = {"target_ids": [target["file_id"]], "reference_ids": [reference["file_id"]]}
    response = stranger.post(f"{API}/jobs", headers=KEYED, json=body)
    assert (response.status_code, response.json()) == (
        404,
        {"code": "unknown_file", "message": response.json()["message"]},
    )
    assert len(server.app.state.jobs) == 1


@pytest.mark.parametrize("body", INVALID_JOBS)
def test_a_job_request_that_breaks_the_contract_never_queues(server: Server, body: dict[str, object]) -> None:
    response = server.client.post(f"{API}/jobs", headers=KEYED, json=body)
    assert (response.status_code, list(response.json())) == (422, ["detail"])
    assert len(server.app.state.jobs) == 0


def test_a_job_needs_an_idempotency_key(server: Server) -> None:
    body = {"target_ids": ["t"], "reference_ids": ["r"]}
    assert server.client.post(f"{API}/jobs", headers=MARKER, json=body).status_code == 422
    assert len(server.app.state.jobs) == 0


@pytest.mark.parametrize(("name", "data", "code"), UNKEPT)
def test_an_upload_the_server_does_not_keep_leaves_nothing_on_disk(
    server: Server, name: str, data: bytes, code: str
) -> None:
    response = upload(server, name, data)
    assert (response.status_code, response.json()["code"]) == (422, code)
    assert stored(server) == []


@pytest.mark.parametrize("data", CUT)
def test_a_wav_shorter_than_its_header_says_is_refused(server: Server, data: bytes) -> None:
    # The library would master what is left of the audio without a word
    response = upload(server, "cut.wav", data)
    assert (response.status_code, response.json()) == (
        422,
        {"code": "truncated", "message": "This WAV ends early. Export the full track and try again."},
    )
    assert stored(server) == []


@pytest.mark.parametrize("data", WHOLE)
def test_a_whole_wav_with_any_chunks_keeps_its_metadata(server: Server, data: bytes) -> None:
    response = upload(server, "whole.wav", data)
    assert response.status_code == 201, response.text
    kept = response.json()
    assert (kept["sample_rate"], kept["channels"], kept["frames"], kept["duration"]) == (RATE, 2, RATE, 1.0)
    assert len(stored(server)) == 1


def test_a_form_with_more_or_less_than_one_file_is_refused(server: Server) -> None:
    small, other = wav_bytes(4, seed=4), wav_bytes(4, seed=5)
    client, headers = server.client, MARKER
    wrong_field = client.post(f"{API}/files", headers=headers, files={"song": ("mix.wav", small, "audio/wav")})
    two_files = client.post(
        f"{API}/files", headers=headers, files=[("file", ("a.wav", small)), ("file", ("b.wav", other))]
    )
    extra_field = client.post(f"{API}/files", headers=headers, files={"file": ("mix.wav", small)}, data={"note": "hi"})
    not_multipart = client.post(f"{API}/files", headers=headers | {"Content-Type": "audio/wav"}, content=small)
    assert [response.status_code for response in (wrong_field, two_files, extra_field, not_multipart)] == [
        422,
        400,
        400,
        422,
    ]
    assert stored(server) == []


def test_oversized_uploads_are_refused_while_they_arrive(server: Server) -> None:
    client, cookie = server.client, server.client.cookies.get(COOKIE)
    too_big = wav_bytes(8, seed=1, channels=2)
    plain = client.post(f"{API}/files", headers=MARKER, files={"file": ("big.wav", too_big, "audio/wav")})
    assert (plain.status_code, plain.content) == (413, b"Content Too Large")
    # No Content-Length: the server has to count the bytes itself
    assert streamed_post(client, cookie, multipart(too_big))[0] == 413
    # Inside the body limit, but the file alone is over its own limit
    over = too_big[: MB + 16_000]
    response = client.post(f"{API}/files", headers=MARKER, files={"file": ("big.wav", over, "audio/wav")})
    assert (response.status_code, response.json()) == (
        413,
        {"code": "file_too_large", "message": "The file is larger than 1 MB"},
    )
    assert stored(server) == []
    # The same road must carry a small file, or the checks above prove nothing
    assert streamed_post(client, cookie, multipart(wav_bytes(4, seed=2)))[0] == 201
    assert len(stored(server)) == 1


def test_an_upload_that_breaks_off_leaves_nothing_on_disk(server: Server) -> None:
    client, cookie = server.client, server.client.cookies.get(COOKIE)
    status, _ = streamed_post(client, cookie, [*multipart(wav_bytes(8, seed=3, channels=2))[:2], None])
    assert status != 201 and stored(server) == []


def test_openapi_describes_the_api_and_there_are_no_help_pages(server: Server) -> None:
    paths = server.client.get("/openapi.json").json()["paths"]

    def parameters(path: str, method: str) -> dict[tuple[str, str], bool]:
        return {(item["in"], item["name"]): item.get("required", False) for item in paths[path][method]["parameters"]}

    assert {(method, path) for path, items in paths.items() for method in items} == OPERATIONS
    for method, path in OPERATIONS:
        # Only the call that opens a session takes a client without a cookie
        opening = (method, path) == ("post", "/api/v1/session")
        assert parameters(path, method)[("cookie", COOKIE)] is not opening
        if method == "post":
            assert parameters(path, method)[("header", "X-Matchering")] is True
    assert parameters("/api/v1/jobs", "post")[("header", "Idempotency-Key")] is True
    assert {"403", "404", "409"} <= set(paths["/api/v1/jobs"]["post"]["responses"])
    # Too large: plain text from the body limit or JSON about the file alone, malformed: either shape
    upload = paths["/api/v1/files"]["post"]["responses"]
    assert set(upload["400"]["content"]) == {"application/json"}
    assert set(upload["413"]["content"]) == {"application/json", "text/plain"}
    both = upload["422"]["content"]["application/json"]["schema"]
    assert {part["$ref"].rsplit("/", 1)[-1] for part in both["anyOf"]} == {"Error", "HTTPValidationError"}
    schema = server.client.get("/openapi.json").json()
    assert {"Error", "HTTPValidationError", "JobStatus", "ItemError"} <= set(schema["components"]["schemas"])
    # An interrupted job reports no code, a library error does: the schema must allow both
    assert schema["components"]["schemas"]["ItemError"]["required"] == ["message"]
    assert "using a reference track" in schema["info"]["summary"]
    assert server.client.get("/docs").status_code == 404 and server.client.get("/redoc").status_code == 404


@pytest.mark.parametrize("value", ["901", "3600", "0", "-5", "soon"])
def test_a_track_limit_the_library_cannot_use_is_refused_at_start(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("MGW_MAX_LENGTH_SEC", value)
    with pytest.raises(ValueError, match="MGW_MAX_LENGTH_SEC"):
        Settings.from_env()


@pytest.mark.parametrize("value", [None, "1", "900"], ids=["default", "one-second", "library-limit"])
def test_the_track_limit_may_be_lower_or_equal_to_the_library_one(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("MGW_MAX_LENGTH_SEC", raising=False)
    else:
        monkeypatch.setenv("MGW_MAX_LENGTH_SEC", value)
    assert Settings.from_env().max_length_sec == (LONGEST_TRACK_SEC if value is None else int(value))
