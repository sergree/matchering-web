# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Reference profiles at the door: what the server accepts as one, and with whose words it refuses the rest."""

import json
from pathlib import Path
from typing import Any

import matchering as mg
import pytest
from fastapi.testclient import TestClient

from matchering_web.settings import Settings
from matchering_web.storage import AUDIO_EXPECTED, PROFILE_EXPECTED

from .helpers import (
    API,
    BASE,
    COOKIE,
    KEYED,
    MARKER,
    RATE,
    Api,
    Server,
    changed_profile,
    library_message,
    profile_bytes_of,
    serve,
    stored,
    wav_bytes,
    widened_profile,
)

DAMAGED = library_message(4107)
MISMATCH = library_message(4108)
UNKNOWN = "The mix or reference is missing or has expired. Upload it again."


def stereo(seed: int, seconds: float) -> bytes:
    return wav_bytes(seconds, seed=seed, channels=2)


def send(server: Server, name: str, data: bytes) -> Any:
    return server.client.post(f"{API}/files", headers=MARKER, files={"file": (name, data, "application/octet-stream")})


def refused(server: Server, name: str, data: bytes, status: int, code: str, message: str) -> None:
    """The upload is refused with these words, and nothing of it stays on the disk."""
    response = send(server, name, data)
    assert (response.status_code, response.json()) == (status, {"code": code, "message": message}), name
    assert not list(server.data.joinpath("files").iterdir()), name


def test_a_profile_is_read_by_the_library_before_it_gets_an_id(server: Server) -> None:
    data = profile_bytes_of([stereo(1, 2), stereo(2, 3)])
    response = send(server, "Duo.MGPROFILE", data)
    assert (response.status_code, response.json()) == (
        201,
        {
            "file_id": response.json()["file_id"],
            "name": "Duo.MGPROFILE",
            "size": len(data),
            "format": "MGPROFILE",
            "sample_rate": RATE,
            "fft_size": 4096,
            "reference_count": 2,
        },
    )
    assert stored(server) == [f"files/{response.json()['file_id']}"]


def test_a_damaged_or_mismatched_profile_is_refused_with_the_words_of_the_library(server: Server) -> None:
    data = profile_bytes_of([stereo(1, 2), stereo(2, 3)])
    odd = json.loads(data)
    odd["references"][1]["match_rms"] = 1e-200
    cases = [
        ("odd.mgprofile", json.dumps(odd).encode(), 422, "4107", DAMAGED),
        ("broken.mgprofile", b'{"format_version": 1, ', 422, "4107", DAMAGED),
        ("empty.mgprofile", b"", 422, "4107", DAMAGED),
        ("no-references.mgprofile", changed_profile(data, references=[]), 422, "4107", DAMAGED),
        ("extra-field.mgprofile", changed_profile(data, note="kept for later"), 422, "4107", DAMAGED),
        ("other-format.mgprofile", changed_profile(data, format_version=2), 422, "4107", DAMAGED),
        ("rate-as-text.mgprofile", changed_profile(data, internal_sample_rate="44100"), 422, "4107", DAMAGED),
        ("track.mgprofile", stereo(1, 2), 422, "4107", DAMAGED),
        (
            "48-kHz.mgprofile",
            profile_bytes_of([stereo(1, 2)], config=mg.Config(internal_sample_rate=48000)),
            422,
            "4108",
            MISMATCH,
        ),
        (
            "fft-8192.mgprofile",
            profile_bytes_of([stereo(1, 2)], config=mg.Config(fft_size=8192)),
            422,
            "4108",
            MISMATCH,
        ),
        (
            "too-many.mgprofile",
            widened_profile(profile_bytes_of([stereo(1, 2)]), 8),
            422,
            "too_many_references",
            "A profile can hold up to 7 references on this server.",
        ),
    ]
    for name, broken, status, code, message in cases:
        refused(server, name, broken, status, code, message)
    # The name decides what a file is, as it does for audio: a profile under another name is no audio
    refused(server, "duo.wav", data, 422, "not_audio", "The file is not audio or its format is not supported")
    # The version that made a profile is worth knowing, and no error
    old = send(server, "old.mgprofile", changed_profile(data, matchering_version="0.0.1"))
    assert old.status_code == 201 and old.json()["reference_count"] == 2
    # A good profile goes through after all the refused ones
    good = server.api.upload("good.mgprofile", data)
    mix = server.api.upload("mix.wav", stereo(5, 3))
    status = server.api.settled(server.api.start(mix, profile=good)["job_id"])
    assert status["state"] == "done"


def test_a_profile_too_large_to_read_whole_is_refused_before_the_library_sees_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Eight files at the most in a job make a limit of one MiB for a profile. Here a track may be four times as long.
    load = mg.Profile.load
    seen: list[str] = []

    def counted(path: str) -> Any:
        seen.append(path)
        return load(path)

    for server in serve(tmp_path, max_upload_bytes=4 * 1024 * 1024, max_decoded_bytes=8 * 1024 * 1024):
        monkeypatch.setattr(mg.Profile, "load", counted)
        limit = 8 * 128 * 1024
        refused(
            server, "over-the-limit.mgprofile", b"x" * (limit + 1), 413, "file_too_large", "The profile exceeds 1 MiB."
        )
        # The bytes stopped at the limit: the library never had to read a large file into memory
        assert seen == []
        refused(server, "at-the-limit.mgprofile", b" " * limit, 422, "4107", DAMAGED)
        # A file exactly at the limit is handed to the library, and that is what it says about it
        assert len(seen) == 1
        monkeypatch.setattr(mg.Profile, "load", load)
        # The next upload is an ordinary track again
        assert server.api.upload("mix.wav", stereo(1, 3))["format"] == "WAV"


def test_the_profile_limit_follows_the_files_and_never_passes_the_upload_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MGW_MAX_UPLOAD_MB", "MGW_MAX_FILES"):
        monkeypatch.delenv(name, raising=False)
    defaults = Settings.from_env()
    assert (defaults.max_profile_bytes, defaults.max_profile_references) == (40 * 128 * 1024, 39)
    monkeypatch.setenv("MGW_MAX_FILES", "10")
    smaller = Settings.from_env()
    assert (smaller.max_profile_bytes, smaller.max_profile_references) == (10 * 128 * 1024, 9)
    monkeypatch.delenv("MGW_MAX_FILES")
    monkeypatch.setenv("MGW_MAX_UPLOAD_MB", "2")
    # A server that takes little of anything takes little of a profile
    assert Settings.from_env().max_profile_bytes == 2 * 1024 * 1024


def test_the_largest_profile_this_server_builds_can_be_sent_back(tmp_path: Path) -> None:
    # Forty files at the most in one job: thirty-nine references beside one mix
    references = [wav_bytes(0.5, seed=number, channels=2) for number in range(39)]
    for server in serve(tmp_path, max_files=40, max_upload_bytes=8 * 1024 * 1024, max_decoded_bytes=8 * 1024 * 1024):
        api, client = server.api, server.client
        refs = [api.upload(f"reference-{number}.wav", data) for number, data in enumerate(references)]
        mix = api.upload("mix.wav", stereo(40, 2))
        status = api.settled(api.start(mix, refs)["job_id"])
        assert status["state"] == "done"
        profile = client.get(status["profile"]).content
        (tmp_path / "shared.mgprofile").write_bytes(profile)
        assert len(mg.Profile.load(tmp_path / "shared.mgprofile").analyses) == 39
        # It fits what an upload may take, and the server takes it back
        assert len(profile) <= 40 * 128 * 1024
        back = api.upload("forty.mgprofile", profile)
        assert (back["format"], back["reference_count"], back["size"]) == ("MGPROFILE", 39, len(profile))
        again = api.settled(api.start(mix, profile=back, key="again")["job_id"])
        assert again["state"] == "done" and "profile" not in again
        for kind in ("wav16", "wav24", "preview_target", "preview_result"):
            assert client.get(again["items"][0][kind]).content == client.get(status["items"][0][kind]).content
        # One reference more than a job may hold is refused by its count
        wider = json.loads(profile)
        wider["references"].append(wider["references"][0])
        response = send(server, "more.mgprofile", json.dumps(wider).encode())
        assert (response.status_code, response.json()) == (
            422,
            {"code": "too_many_references", "message": "A profile can hold up to 39 references on this server."},
        )


def test_a_profile_and_a_track_cannot_change_sides(server: Server) -> None:
    api, client, clock = server.api, server.client, server.clock
    own = api.upload("duo.mgprofile", profile_bytes_of([stereo(3, 2), stereo(4, 2)]))
    clock.skip(300)
    mix = api.upload("mix.wav", stereo(1, 4))
    reference = api.upload("reference.wav", stereo(2, 4))
    pair = {"target_ids": [mix["file_id"]], "reference_ids": [reference["file_id"]]}
    for sent, answer in (
        ({**pair, "target_ids": [own["file_id"]]}, {"code": "audio_expected", "message": AUDIO_EXPECTED}),
        (
            {**pair, "reference_ids": [reference["file_id"], own["file_id"]]},
            {"code": "audio_expected", "message": AUDIO_EXPECTED},
        ),
        (
            {"target_ids": [mix["file_id"]], "profile_id": mix["file_id"]},
            {"code": "profile_expected", "message": PROFILE_EXPECTED},
        ),
        # Both sides at once, no side at all, and null where leaving the field out was meant
        ({**pair, "profile_id": own["file_id"]}, "Send either reference_ids or profile_id, but not both."),
        ({"target_ids": [mix["file_id"]], "profile_id": None}, "Omit optional fields instead of sending null."),
    ):
        response = client.post(f"{API}/jobs", headers=KEYED, json=sent)
        if isinstance(answer, str):
            # What is wrong with the request itself is told by the list of FastAPI
            assert (response.status_code, list(response.json())) == (422, ["detail"]), response.text
            assert answer in response.json()["detail"][0]["msg"], response.text
        else:
            assert (response.status_code, response.json()) == (422, answer), response.text
    assert len(server.jobs) == 0 and not list(server.data.joinpath("jobs").iterdir())
    session = server.storage.session(client.cookies.get(COOKIE))
    assert session is not None and sum(file.pins for file in session.files.values()) == 0
    # An unknown, a foreign, and an expired profile get one answer on that side, as on any other
    stranger = Api(TestClient(server.app, base_url=BASE))
    foreign = stranger.upload("theirs.mgprofile", profile_bytes_of([stereo(5, 2)]))
    clock.skip(301)
    for gone in ("missing", foreign["file_id"], own["file_id"]):
        response = client.post(f"{API}/jobs", headers=KEYED, json={"target_ids": [mix["file_id"]], "profile_id": gone})
        assert (response.status_code, response.json()) == (404, {"code": "unknown_file", "message": UNKNOWN}), gone
