# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The settings of one job: what the API refuses, what every mix gets, and what the server asks room for."""

import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from matchering_web.jobs import NO_GRAPH
from matchering_web.settings import PREVIEW_FRAMES
from matchering_web.storage import (
    NO_SPACE,
    PROFILE_BYTES,
    PROFILE_FILE,
    REPORT_BYTES,
    REPORT_FILE,
    WAV_HEADER,
    TrackInfo,
    master_bytes,
    output_bytes,
)
from matchering_web.worker import Task

from .helpers import (
    API,
    COOKIE,
    DEFAULTS,
    MASTERS,
    PLENTY,
    RATE,
    Server,
    assert_archive,
    assert_download,
    master_directly,
    processes_of,
    profile_bytes_of,
    render,
    signal_of,
    silent_bytes,
    wav_bytes,
)

GRAPH = "report"


def stereo(seed: int, seconds: float, rate: int = RATE) -> bytes:
    return wav_bytes(seconds, seed=seed, channels=2, rate=rate)


def refuse(token: str) -> None:
    raise ValueError(f"not JSON: {token}")


def peak(data: bytes) -> float:
    return float(np.abs(sf.read(io.BytesIO(data), always_2d=True)[0]).max())


BAD_SETTINGS = [
    ({"eq_strength": True}, "eq_strength"),
    ({"eq_strength": "0.5"}, "eq_strength"),
    ({"eq_strength": None}, "eq_strength"),
    ({"eq_strength": 1.5}, "eq_strength"),
    ({"eq_strength": -0.01}, "eq_strength"),
    ({"dither": 1}, "dither"),
    ({"dither": "true"}, "dither"),
    ({"dither": None}, "dither"),
    ({"float32": 0}, "float32"),
    ({"float32": None}, "float32"),
    ({"loudness": True}, "loudness"),
]


def test_settings_that_break_the_contract_are_refused_as_json_before_anything_is_queued(server: Server) -> None:
    api, client = server.api, server.client
    mix = api.upload("mix.wav", stereo(1, 4))
    reference = api.upload("reference.wav", stereo(2, 4))
    pair = {"target_ids": [mix["file_id"]], "reference_ids": [reference["file_id"]]}
    refused = [
        *({**pair, "settings": settings} for settings, _ in BAD_SETTINGS),
        {**pair, "settings": "loud"},
        {**pair, "settings": None},
        {**pair, "settings": []},
        {**pair, "eq_strength": 0.5},
        {**pair, "reference_ids": None, "profile_id": reference["file_id"]},
        {**pair, "profile_id": None},
        {**pair, "reference_ids": None},
    ]
    headers = {"X-Matchering": "1", "Idempotency-Key": "later"}
    for sent in refused:
        response = client.post(f"{API}/jobs", headers=headers, json=sent)
        assert (response.status_code, list(response.json())) == (422, ["detail"]), sent
        json.loads(response.content, parse_constant=refuse)
    # Python writes numbers that JSON does not have as literals. The answer has to be JSON all the same.
    for literal in ("NaN", "Infinity", "-Infinity", "1e999"):
        text = (
            f'{{"target_ids": [{json.dumps(mix["file_id"])}], "reference_ids": [{json.dumps(reference["file_id"])}], '
            f'"settings": {{"eq_strength": {literal}}}}}'
        )
        response = client.post(f"{API}/jobs", headers=headers | {"Content-Type": "application/json"}, content=text)
        assert response.status_code == 422, literal
        [error] = response.json()["detail"]
        assert error["loc"] == ["body", "settings", "eq_strength"] and isinstance(error["input"], str)
        json.loads(response.content, parse_constant=refuse)
    assert len(server.jobs) == 0 and not list(server.data.joinpath("jobs").iterdir())
    session = server.storage.session(client.cookies.get(COOKIE))
    assert session is not None
    # No refused request pinned a file or took the key: the same key starts a job now
    assert sum(file.pins for file in session.files.values()) == 0
    assert api.start(mix, reference, "later")["state"] in ("queued", "running")


SETTINGS = [None, DEFAULTS, {"eq_strength": 0}, {"eq_strength": 0.47, "dither": False, "float32": True}]


@pytest.mark.parametrize("settings", SETTINGS)
def test_every_mix_gets_the_settings_and_sounds_like_a_direct_call(
    server: Server, tmp_path: Path, settings: dict[str, Any] | None
) -> None:
    api, client = server.api, server.client
    mixes = [("one.wav", stereo(1, 4)), ("two.wav", stereo(2, 3, rate=48000))]
    references = [stereo(9, 4), stereo(8, 3, rate=48000)]
    targets = [api.upload(name, data) for name, data in mixes]
    refs = [api.upload(f"reference-{number}.wav", data) for number, data in enumerate(references)]
    with processes_of(server) as started:
        status = api.settled(api.start(targets, refs, settings=settings)["job_id"])
    assert status["state"] == "done"
    # The answer names the settings with the defaults put in for what the request left out
    assert status["settings"] == {**DEFAULTS, **(settings or {})}
    # One process for the profile and one for every mix: a float master and a graph cost no process
    assert [process.exitcode for process in started] == [0, 0, 0]
    float32 = bool(settings and settings.get("float32"))
    kinds = ("wav16", "wav24", "preview_target", "preview_result", *(("wav32",) if float32 else ()))
    direct = [
        master_directly(tmp_path / f"direct-{number}", data, references, settings)
        for number, (_, data) in enumerate(mixes)
    ]
    # The second mix needs resampling regardless of the export settings
    assert [item.get("warnings") for item in status["items"]] == [None, [3003]]
    for item, (name, _), (files, graph) in zip(status["items"], mixes, direct, strict=True):
        assert item["state"] == "done" and set(item) - {"warnings"} == {"target_id", "state", GRAPH, *kinds}
        for kind in kinds:
            assert_download(client.get(item[kind]), files[kind], kind)
        response = client.get(item[GRAPH])
        assert_download(response, response.content, GRAPH, "application/json")
        # Only the two fields of the report that a client needs, exactly as the library reports them
        assert response.json() == graph and set(graph) == {"eq", "limiter"}
        assert graph["eq"]["bypassed"] is bool(settings and settings.get("eq_strength") == 0)
        assert f'filename="{name[:-4]} (Matchering report).json"' in response.headers["content-disposition"]
    # The archive holds every file with all the bytes that its link gives
    masters = (*MASTERS, "wav32") if float32 else MASTERS
    offered = [{kind: client.get(item[kind]).content for kind in masters} for item in status["items"]]
    assert_archive(client.get(status["zip"]), offered, [(1, "one"), (2, "two")], masters)


def test_the_float_master_adds_a_file_and_changes_nothing_else(server: Server, tmp_path: Path) -> None:
    api, client = server.api, server.client
    # A quiet mix with one loud click: beside a loud reference, matching the level lifts the click above full scale
    signal = 0.1 * signal_of(3, seed=1, channels=2)
    signal[RATE : RATE + 60] = 0.95
    mix, reference = render(signal, "PCM_24"), stereo(2, 4)
    target, ref = api.upload("mix.wav", mix), api.upload("reference.wav", reference)
    plain = api.settled(api.start(target, ref, "plain")["job_id"])
    with_float = api.settled(api.start(target, ref, "float", settings={"float32": True})["job_id"])
    assert plain["state"] == with_float["state"] == "done"
    [first], [second] = plain["items"], with_float["items"]
    assert "wav32" not in first and "wav32" in second
    # The two PCM masters and the two previews are the same files, with or without the float master
    for kind in ("wav16", "wav24", "preview_target", "preview_result"):
        assert client.get(second[kind]).content == client.get(first[kind]).content
    plain_master = client.get(second["wav24"]).content
    floating = client.get(second["wav32"]).content
    # The PCM master is limited, the float master keeps its peaks, and B is the preview of the limited one
    assert peak(plain_master) <= 1.0 < peak(floating)
    info = sf.info(io.BytesIO(floating))
    assert (info.format, info.subtype, info.samplerate, info.channels) == ("WAV", "FLOAT", RATE, 2)
    files, _ = master_directly(tmp_path / "direct", mix, reference, {"float32": True})
    assert_download(client.get(second["wav32"]), files["wav32"], "wav32")
    assert client.get(second["preview_result"]).content == files["preview_result"]


def test_a_retry_repeats_the_settings_and_the_right_side_or_it_is_a_conflict(
    server: Server, idle: Callable[..., None], album: Any
) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = idle, album.scan
    mix, reference = api.upload("mix.wav", stereo(1, 4)), api.upload("reference.wav", stereo(2, 4))
    profile = api.upload("duo.mgprofile", profile_bytes_of([stereo(3, 2), stereo(4, 2)]))
    first = api.start(mix, reference, "double-click", settings={"eq_strength": 0.5})
    for settings in ({"eq_strength": 0.5}, {"eq_strength": 0.5, "dither": True, "float32": False}):
        assert api.start(mix, reference, "double-click", settings=settings)["job_id"] == first["job_id"]
    for settings in (
        None,
        {},
        {"eq_strength": 0.6},
        {"eq_strength": 0.5, "dither": False},
        {"eq_strength": 0.5, "float32": True},
    ):
        response = api.request(mix, reference, "double-click", settings=settings)
        assert (response.status_code, response.json()["code"]) == (409, "idempotency_conflict"), settings
    # The same mix from the profile is another request, and so is the same mix from another profile
    other = api.request(mix, profile=profile, key="double-click", settings={"eq_strength": 0.5})
    assert (other.status_code, other.json()["code"]) == (409, "idempotency_conflict")
    from_profile = api.start(mix, profile=profile, key="from-profile", settings={"eq_strength": 0.5})
    solo = api.upload("solo.mgprofile", profile_bytes_of([stereo(5, 2)]))
    same_files = api.request(mix, profile=solo, key="from-profile", settings={"eq_strength": 0.5})
    assert (same_files.status_code, same_files.json()["code"]) == (409, "idempotency_conflict")
    assert (
        api.start(mix, profile=profile, key="from-profile", settings={"eq_strength": 0.5})["job_id"]
        == from_profile["job_id"]
    )
    # Without room for a new job, the same request still gets its own job back
    server.space.free = 0
    assert api.start(mix, reference, "double-click", settings={"eq_strength": 0.5})["job_id"] == first["job_id"]
    server.space.free = PLENTY
    # Settings left out equal the defaults spelled out, number or not
    second = api.start(mix, reference, "plain")
    for settings in (DEFAULTS, {}, {"eq_strength": 1}, {**DEFAULTS, "eq_strength": 1}):
        assert api.start(mix, reference, "plain", settings=settings)["job_id"] == second["job_id"]
    assert len(server.jobs) == 3


def test_the_room_a_job_needs_covers_the_float_masters_and_the_graphs(server: Server) -> None:
    api = server.api
    mixes = [stereo(1, 4), stereo(2, 3)]
    targets = [api.upload(f"mix-{number}.wav", data) for number, data in enumerate(mixes)]
    refs = [api.upload("reference.wav", stereo(9, 4))]
    status = api.settled(api.start(targets, refs, settings={"float32": True})["job_id"])
    assert status["state"] == "done"
    folder = server.data / "jobs" / status["job_id"]
    # With one byte less than the job really wrote free above the reserve of the disk, the same job is refused
    written = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    server.space.free = written - 1 + server.reserve
    refused = api.request(targets, refs, "room", settings={"float32": True})
    assert (refused.status_code, refused.json()["code"]) == (507, "not_enough_space")
    server.space.free = PLENTY
    # By the numbers: a float master is eight bytes a frame and one header more
    meta = TrackInfo("WAV", "PCM_16", RATE, 2, 4 * RATE, 4.0)
    more = 4 * RATE * 8 + WAV_HEADER
    assert master_bytes(meta, True) - master_bytes(meta) == output_bytes(meta, True) - output_bytes(meta) == more
    previews = 2 * (WAV_HEADER + min(4 * RATE, PREVIEW_FRAMES) * 4)
    assert output_bytes(meta) - master_bytes(meta) - previews == REPORT_BYTES
    # What the library wrote fits what was asked: every file of a mix, its masters for the ZIP, and the profile
    for place in ("01", "02"):
        sizes = {path.name: path.stat().st_size for path in (folder / place).iterdir()}
        masters = sum(size for name, size in sizes.items() if name.startswith("master"))
        assert masters <= master_bytes(meta, True) and sum(sizes.values()) <= output_bytes(meta, True)
        assert sizes[REPORT_FILE] <= REPORT_BYTES
    assert (folder / PROFILE_FILE).stat().st_size <= PROFILE_BYTES


def test_a_graph_that_cannot_be_written_costs_its_link_and_no_master(server: Server, tmp_path: Path) -> None:
    api, client, jobs = server.api, server.client, server.jobs
    mix, reference = stereo(1, 4), stereo(2, 4)
    target, ref = api.upload("mix.wav", mix), api.upload("reference.wav", reference)
    start = jobs._start
    started: list = []

    def blocked(run: Callable[..., None], task: Any, job: Any) -> Any:
        if isinstance(task, Task):
            # A folder where the graph belongs: no worker can write its file there
            Path(task.report).mkdir()
        answer = start(run, task, job)
        started.append(answer[1])
        return answer

    with patch.object(jobs, "_start", blocked):
        status = api.settled(api.start(target, ref)["job_id"])
    assert status["state"] == "done" and [process.exitcode for process in started] == [0]
    [item] = status["items"]
    files, _ = master_directly(tmp_path / "direct", mix, reference)
    assert set(item) == {"target_id", "state", *files}
    for kind, data in files.items():
        assert_download(client.get(item[kind]), data, kind)
    # The folder in the way is gone
    assert not (server.data / "jobs" / status["job_id"] / "01" / "eq-and-limiter.json").exists()
    # The missing graph is told where the graph is needed, and it costs the loudness nothing
    code, waiting = api.details(status["job_id"], target["file_id"])
    assert code == 202 and waiting["items"][0]["details"] == {"state": "queued"}
    details = api.measured(status["job_id"], 0)
    assert details["state"] == "failed" and details["error"] == NO_GRAPH
    assert set(details) == {"state", "before", "after", "error"}


def test_an_archive_past_the_usual_zip_limits_is_still_one_zip(server: Server) -> None:
    api, client = server.api, server.client
    mixes = [wav_bytes(2, seed=number, channels=2) for number in (1, 2, 3)]
    targets = [api.upload(f"mix-{number}.wav", data) for number, data in enumerate(mixes)]
    refs = [api.upload("reference.wav", wav_bytes(3, seed=9, channels=2))]
    # A ZIP usually holds up to four gigabytes an entry and 65535 entries. Here every entry goes past both.
    with (
        patch.object(zipfile, "ZIP64_LIMIT", 100),
        patch.object(zipfile, "ZIP_FILECOUNT_LIMIT", 2),
    ):
        status = api.settled(api.start(targets, refs, settings={"float32": True})["job_id"])
        response = client.get(status["zip"])
    assert status["state"] == "done"
    assert_download(response, response.content, "zip", "application/zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        entries = archive.infolist()
        assert archive.testzip() is None and len(entries) == 9
        assert len(set(archive.namelist())) == 9
        # The limits were really crossed: the entries carry the extra fields of ZIP64
        assert all(entry.extra for entry in entries)
        # Every file in the archive is the very file that its link gives
        offered = [client.get(item[kind]).content for item in status["items"] for kind in (*MASTERS, "wav32")]
        assert [archive.read(entry) for entry in entries] == offered


def test_the_room_a_mix_needs_while_the_job_runs_counts_its_float_master(server: Server, album: ModuleType) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = album.wait_first, album.scan
    mixes = [api.upload(f"mix-{number}.wav", stereo(number, 4)) for number in (1, 2, 3)]
    refs = [api.upload("reference.wav", stereo(9, 4))]
    job_id = api.start(mixes, refs, settings={"float32": True})["job_id"]
    api.at_item(job_id, 0, "running", "loading")
    meta = TrackInfo("WAV", "PCM_16", RATE, 2, 4 * RATE, 4.0)
    # Somebody else uses the disk while the first mix is written: what is left covers a mix without its float master
    server.space.free = server.reserve + output_bytes(meta)
    (server.data / "release").touch()
    status = api.settled(job_id)
    server.space.free = PLENTY
    # The next mix would need its float master on top of that, so it is never started
    assert status["error"] == {"message": NO_SPACE}
    assert [item["state"] for item in status["items"][1:]] == ["cancelled", "cancelled"]


@pytest.mark.parametrize("how", ["fails", "is cancelled", "runs out of room"])
def test_a_finished_mix_keeps_its_float_master_and_its_graph_however_the_rest_ends(
    server: Server, tmp_path: Path, how: str
) -> None:
    api, client = server.api, server.client
    mixes = {"good.wav": stereo(1, 4), "other.wav": stereo(2, 4), "last.wav": stereo(3, 4)}
    reference = stereo(9, 4)
    if how == "fails":
        mixes["other.wav"] = silent_bytes(4)
    targets = [api.upload(name, data) for name, data in mixes.items()]
    ref = api.upload("reference.wav", reference)
    settings = {"float32": True}
    if how == "fails":
        status = api.settled(api.start(targets, ref, settings=settings)["job_id"])
        assert status["state"] == "partial"
        assert [item["state"] for item in status["items"]] == ["done", "failed", "done"]
    else:
        job_id = api.start(targets, ref, settings=settings)["job_id"]
        api.at_item(job_id, 1, "running")
        if how == "is cancelled":
            api.cancel(job_id)
        else:
            # Somebody else fills the disk while the second mix is being written
            server.space.free = server.reserve
        status = api.settled(job_id)
        server.space.free = PLENTY
        if how == "is cancelled":
            assert status["state"] == "cancelled"
            assert [item["state"] for item in status["items"]] == ["done", "cancelled", "cancelled"]
        else:
            # The disk stopped the job after the second mix; with no room left, there is no archive either
            assert status["state"] == "partial" and status["error"] == {"message": NO_SPACE}
            assert [item["state"] for item in status["items"]] == ["done", "done", "cancelled"]
            assert "zip" not in status
    finished = [item for item in status["items"] if item["state"] == "done"]
    files, graph = master_directly(tmp_path / "direct", mixes["good.wav"], reference, settings)
    [first] = finished[:1]
    assert set(first) == {"target_id", "state", GRAPH, *files}
    for kind, data in files.items():
        assert_download(client.get(first[kind]), data, kind)
    assert client.get(first[GRAPH]).json() == graph
    if "zip" in status:
        offered = [{kind: client.get(item[kind]).content for kind in files} for item in finished]
        kept = {item["target_id"] for item in finished}
        # A name keeps the place of its mix in the request, also when a mix before it failed
        placed = [
            (place, name[:-4])
            for place, (name, target) in enumerate(zip(mixes, targets, strict=True), start=1)
            if target["file_id"] in kept
        ]
        assert_archive(client.get(status["zip"]), offered, placed, (*MASTERS, "wav32"))
