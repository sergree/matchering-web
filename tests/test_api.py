# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Who may call the API, what it refuses, and what it keeps."""

import struct
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from matchering_web.app import API, COOKIE, create_app
from matchering_web.schema import JobRequest, JobStatus
from matchering_web.settings import LONGEST_TRACK_SEC, MB, Settings

from .helpers import (
    BASE,
    KEYED,
    MARKER,
    RATE,
    Server,
    chunk,
    library_message,
    multipart,
    parts_of,
    rf64,
    stored,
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
    # Each file may appear only once per list
    {"target_ids": ["t", "t"], "reference_ids": ["r"]},
    {"target_ids": ["t"], "reference_ids": ["r", "r"]},
    {"target_ids": "t", "reference_ids": ["r"]},
    {"target_ids": [1], "reference_ids": ["r"]},
    {"target_ids": ["t"], "reference_ids": ["r"], "profile_id": "p"},
    # A field nobody knows is not ignored, whoever sends it
    {"target_ids": ["t"], "reference_ids": ["r"], "loudness": True},
    {"target_ids": ["t"], "reference_ids": ["r"], "profile_id": None},
    {},
]
OPERATIONS = {
    ("post", "/api/v1/session"),
    ("post", "/api/v1/files"),
    ("post", "/api/v1/files/check"),
    ("post", "/api/v1/jobs"),
    ("get", "/api/v1/jobs/{job_id}"),
    ("get", "/api/v1/jobs/{job_id}/files/{output_id}"),
    ("post", "/api/v1/jobs/{job_id}/items/{target_id}/details"),
    ("post", "/api/v1/jobs/{job_id}/cancel"),
}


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


def test_check_uploads_is_scoped_to_the_session_and_does_not_renew_files(server: Server) -> None:
    path = f"{API}/files/check"
    first = server.api.upload("one.wav", wav_bytes(4, seed=1))["file_id"]
    server.clock.skip(300)
    second = server.api.upload("two.wav", wav_bytes(4, seed=2))["file_id"]
    body = {"file_ids": [second, "missing", first]}
    other = TestClient(server.app, base_url=BASE)
    assert other.post(path, headers=MARKER, json=body).status_code == 403
    other.post(f"{API}/session", headers=MARKER)
    assert other.post(path, headers=MARKER, json=body).json() == []
    assert server.client.post(path, headers=MARKER, json=body).json() == [second, first]
    server.clock.skip(300)
    assert server.client.post(path, headers=MARKER, json=body).json() == [second]
    for ids in ([], [first] * 9):
        assert server.client.post(path, headers=MARKER, json={"file_ids": ids}).status_code == 422


def test_two_ports_share_a_cookie_jar_but_keep_their_sessions(server: Server, tmp_path: Path) -> None:
    first = server.client
    mix = server.api.upload("one.wav", wav_bytes(2, seed=1))["file_id"]
    path = f"{API}/files/check"
    settings = replace(Settings.from_env(), data_dir=str(tmp_path / "second"))
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8361") as second:
        second.cookies.jar = first.cookies.jar
        assert second.post(f"{API}/session", headers=MARKER).json()["created"]
        for client, expected in ((first, [mix]), (second, [])):
            response = client.post(path, headers=MARKER, json={"file_ids": [mix]})
            assert response.json() == expected
            assert not client.post(f"{API}/session", headers=MARKER).json()["created"]

    # A proxy can expose the same server on a different port
    for port in (8360, 5173, 8360):
        host = {"Host": f"127.0.0.1:{port}"}
        opened = first.post(f"{API}/session", headers=MARKER | host)
        cookie = opened.headers["set-cookie"].partition("=")[0]
        paths = first.get("/openapi.json", headers=host).json()["paths"]
        for route in (path, f"{API}/session"):
            params = paths[route]["post"]["parameters"]
            [param] = [p for p in params if p["in"] == "cookie"]
            assert param["name"] == cookie and param["required"] == (route == path)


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


@pytest.mark.parametrize(
    "body",
    [
        {"target_ids": ["t", "u"], "reference_ids": ["r"]},
        {"target_ids": ["t"], "reference_ids": ["r", "s"]},
        {"target_ids": ["t", "u"], "reference_ids": ["r", "s"]},
    ],
)
def test_longer_lists_are_a_valid_request_whose_unknown_ids_are_a_404(server: Server, body: dict[str, object]) -> None:
    # The old ban on several IDs is gone, and an unknown file is still no request validation error
    response = server.client.post(f"{API}/jobs", headers=KEYED, json=body)
    assert (response.status_code, response.json()) == (
        404,
        {"code": "unknown_file", "message": "The mix or reference is missing or has expired. Upload it again."},
    )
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
        {"code": "file_too_large", "message": "The file exceeds 1 MiB."},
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
    assert {"403", "404", "409", "422", "507"} <= set(paths["/api/v1/jobs"]["post"]["responses"])
    jobs = paths["/api/v1/jobs"]["post"]["responses"]["422"]["content"]["application/json"]["schema"]
    assert {part["$ref"].rsplit("/", 1)[-1] for part in jobs["anyOf"]} == {"Error", "HTTPValidationError"}
    # Too large: plain text from the body limit or JSON about the file alone, malformed: either shape
    upload = paths["/api/v1/files"]["post"]["responses"]
    assert set(upload["400"]["content"]) == {"application/json"}
    assert set(upload["413"]["content"]) == {"application/json", "text/plain"}
    assert "507" in upload
    both = upload["422"]["content"]["application/json"]["schema"]
    assert {part["$ref"].rsplit("/", 1)[-1] for part in both["anyOf"]} == {"Error", "HTTPValidationError"}
    schema = server.client.get("/openapi.json").json()
    models = schema["components"]["schemas"]
    assert {"Error", "HTTPValidationError", "JobStatus", "ItemError", "JobError"} <= set(models)
    # An interrupted job reports no code, a library error does: the schema must allow both
    assert models["ItemError"]["required"] == ["message"]
    assert models["JobError"]["required"] == ["message"]
    assert set(models["JobStatus"]["required"]) == {"job_id", "state", "settings", "items"}
    assert set(models["JobStatus"]["properties"]) == {
        "job_id",
        "state",
        "stage",
        "reference_count",
        "reference_index",
        "reference_id",
        "items",
        "settings",
        "error",
        "zip",
        "profile",
        "expires_at",
    }
    assert set(models["JobStage"]["enum"]) == {"analyzing", "mastering", "packaging"}
    assert "partial" in models["State"]["enum"]
    assert {"wav16", "wav24", "preview_target", "preview_result"} <= set(models["Item"]["properties"])
    assert {"wav32", "report", "details", "warnings"} <= set(models["Item"]["properties"])
    assert set(models["TrackDetails"]["properties"]) == {"state", "before", "after", "error"}
    request = models["JobRequest"]["properties"]
    assert request["target_ids"]["minItems"] == 1 and request["reference_ids"]["minItems"] == 1
    # What may be left out is absent in the schema: no default of null that a client would send back
    for name in ("reference_ids", "profile_id", "settings"):
        assert "default" not in request[name] and {"type": "null"} not in request[name].get("anyOf", [])
        # A title is there as text or not at all: a null in the schema is no title
        assert "title" not in request[name] or isinstance(request[name]["title"], str)
    assert models["JobRequest"]["additionalProperties"] is False
    # The schema itself says that the right side is one of the two, and that a list names each file once
    assert models["JobRequest"]["oneOf"] == [{"required": ["reference_ids"]}, {"required": ["profile_id"]}]
    assert request["target_ids"]["uniqueItems"] is True and request["reference_ids"]["uniqueItems"] is True
    # Both kinds of the right side are shown, and every example is a whole request that the server takes
    sides = set()
    for example in models["JobRequest"]["examples"]:
        taken = JobRequest.model_validate(example)
        sides.add("profile_id" if taken.profile_id is not None else "reference_ids")
    assert sides == {"reference_ids", "profile_id"}
    settings = models["JobSettings"]
    assert (
        set(settings["properties"]) == {"eq_strength", "dither", "float32"}
        and settings["additionalProperties"] is False
    )
    assert [settings["properties"][name]["default"] for name in ("eq_strength", "dither", "float32")] == [
        1.0,
        True,
        False,
    ]
    assert (settings["properties"]["eq_strength"]["minimum"], settings["properties"]["eq_strength"]["maximum"]) == (
        0,
        1,
    )
    # A WAV, a ZIP, a report, and a profile leave through the same route; JSON comes as an object
    files = paths["/api/v1/jobs/{job_id}/files/{output_id}"]["get"]["responses"]["200"]["content"]
    assert set(files) == {"audio/wav", "application/zip", "application/json"}
    assert files["application/json"]["schema"]["type"] == "object"
    # The schema shows a job on its way as well as after it ended, and every example is a real answer
    for path, method in (("/api/v1/jobs/{job_id}", "get"), ("/api/v1/jobs/{job_id}/cancel", "post")):
        shown = paths[path][method]["responses"]["200"]["content"]["application/json"]
        assert "schema" in shown and {"analyzing", "mastering", "partial", "reference failed"} <= set(shown["examples"])
        for example in shown["examples"].values():
            JobStatus.model_validate(example["value"])
    # Details answers with the same job: while the request waits, and after it was handled
    details = paths["/api/v1/jobs/{job_id}/items/{target_id}/details"]["post"]["responses"]
    assert {"202", "200", "403", "404", "409"} <= set(details)
    for code in ("202", "200"):
        shown = details[code]["content"]["application/json"]
        assert shown["schema"] == {"$ref": "#/components/schemas/JobStatus"}
        for example in shown["examples"].values():
            status = JobStatus.model_validate(example["value"])
            # A finished job says until when its results can be fetched
            assert status.expires_at is not None
    # A finished album shows its archive, and a pair that lost only its graph keeps the link to its profile
    queued = details["202"]["content"]["application/json"]["examples"]["queued"]["value"]
    failed = details["200"]["content"]["application/json"]["examples"]["failed"]["value"]
    assert len(queued["items"]) == 2 and "zip" in queued
    assert "report" not in failed["items"][0] and "profile" in failed
    upload = paths["/api/v1/files"]["post"]["responses"]["201"]["content"]["application/json"]["schema"]
    assert {part["$ref"].rsplit("/", 1)[-1] for part in upload["anyOf"]} == {"FileInfo", "ProfileInfo"}
    assert "using reference tracks" in schema["info"]["summary"]
    assert server.client.get("/docs").status_code == 404 and server.client.get("/redoc").status_code == 404


def test_the_examples_of_the_schema_tell_of_one_job_with_the_texts_of_the_library(server: Server) -> None:
    operation = server.client.get("/openapi.json").json()["paths"][f"{API}/jobs/{{job_id}}"]["get"]
    examples = operation["responses"]["200"]["content"]["application/json"]["examples"]
    mixes = set()
    for example in examples.values():
        status = JobStatus.model_validate(example["value"])
        mixes.add(tuple(item.target_id for item in status.items))
        for error in (status.error, *(item.error for item in status.items)):
            # A code of the library comes with the text of the library, never with one of the server
            if error is not None and error.code is not None:
                assert error.message == library_message(error.code)
    # Every example tells of the same job, three mixes on their way from the analysis to the end
    assert len(examples) == 4 and mixes == {("mix1", "mix2", "mix3")}
    assert examples["partial"]["value"]["items"][1]["error"]["code"] == 4005
    assert examples["reference failed"]["value"]["error"]["reference_id"] == "ref2"


def test_the_descriptions_of_the_schema_say_what_a_client_must_know(server: Server) -> None:
    paths = server.client.get("/openapi.json").json()["paths"]
    start = paths["/api/v1/jobs"]["post"]["description"]
    assert "using the same blend of equally weighted references for each mix" in start
    # The limits are those of this very server, and files of both lists count together
    assert "8 files" in start and "both mixes and references" in start
    assert "16 MiB for uploads" in start and "48 MiB for decoded audio" in start
    lists = paths["/api/v1/jobs"]["post"]["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    request = server.client.get("/openapi.json").json()["components"]["schemas"][lists.rsplit("/", 1)[-1]]
    assert "Each file ID appears once" in request["properties"]["target_ids"]["description"]
    poll = paths[f"{API}/jobs/{{job_id}}"]["get"]["description"]
    assert "check for a zip link when the job ends" in poll
    assert "If the archive fails, the individual WAV files are still available" in poll
    # A cancel has nothing left to stop once every mix is over
    assert "cancellation has no effect" in paths[f"{API}/jobs/{{job_id}}/cancel"]["post"]["description"]
    # The link to the archive is not promised for every job that ended
    zip_link = server.client.get("/openapi.json").json()["components"]["schemas"]["JobStatus"]["properties"]["zip"]
    assert "after the server successfully creates the archive" in zip_link["description"]
    # What a client must know before it sends a profile, a setting, or a request for Details
    upload = paths["/api/v1/files"]["post"]["description"]
    assert "with the extension `.mgprofile`" in upload and "4107" in upload and "4108" in upload
    assert "reference_ids" in start and "profile_id" in start and "settings" in start
    details = paths[f"{API}/jobs/{{job_id}}/items/{{target_id}}/details"]["post"]["description"]
    assert "without a body" in details and "Nothing is mastered again" in details
    assert "returns the same request" in details


def test_the_same_file_id_twice_is_refused_with_a_plain_sentence(server: Server) -> None:
    body = {"target_ids": ["t", "t"], "reference_ids": ["r"]}
    response = server.client.post(f"{API}/jobs", headers=KEYED, json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Value error, Each file ID can appear only once per list."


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


def test_job_limits_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = Settings.from_env()
    assert (defaults.max_files, defaults.max_total_bytes, defaults.max_total_decoded_bytes) == (
        40,
        8192 * MB,
        16384 * MB,
    )
    assert defaults.disk_reserve_bytes == 64 * MB
    monkeypatch.setenv("MGW_MAX_FILES", "12")
    monkeypatch.setenv("MGW_MAX_TOTAL_MB", "1500")
    monkeypatch.setenv("MGW_MAX_DECODED_TOTAL_MB", "3000")
    monkeypatch.setenv("MGW_DISK_RESERVE_MB", "5")
    limits = Settings.from_env()
    assert (limits.max_files, limits.max_total_bytes, limits.max_total_decoded_bytes) == (12, 1500 * MB, 3000 * MB)
    assert limits.disk_reserve_bytes == 5 * MB


@pytest.mark.parametrize(
    "name", ["MGW_MAX_FILES", "MGW_MAX_TOTAL_MB", "MGW_MAX_DECODED_TOTAL_MB", "MGW_DISK_RESERVE_MB"]
)
@pytest.mark.parametrize("value", ["0", "-1", "two", "1.5"])
def test_a_job_limit_that_is_not_a_whole_positive_number_is_refused_at_start(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Settings.from_env()


def test_file_limit_leaves_room_for_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MGW_MAX_FILES", "1")
    with pytest.raises(ValueError, match="MGW_MAX_FILES"):
        Settings.from_env()
    monkeypatch.setenv("MGW_MAX_FILES", "2")
    assert Settings.from_env().max_profile_references == 1
