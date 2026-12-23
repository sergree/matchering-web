# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Jobs with several mixes under workers that the test controls: order, downloads, cancel, errors, disk."""

import errno
import io
import logging
import os
import re
import struct
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

import matchering_web.app as app_module
import matchering_web.jobs as jobs_module
from matchering_web.app import API, COOKIE
from matchering_web.jobs import INTERRUPTED, NO_ARCHIVE, NO_ARCHIVE_DISK
from matchering_web.storage import DISK_FULL, NO_SPACE, OUTPUT_FILES, File, Rejected, whole

from .helpers import (
    BASE,
    DEFAULTS,
    MARKER,
    MASTERS,
    MB,
    OUTPUTS,
    PLENTY,
    SONG,
    Api,
    Server,
    gone,
    hidden_link,
    library_message,
    parts_of,
    processes_of,
    serve,
    stand_in,
    starts,
    stored,
    wav_bytes,
    wave,
)

Worker = Callable[..., None]
NAMES = ("one.wav", "two.wav", "three.wav")


def post(server: Server, targets: list[dict], references: list[dict], key: str = "key"):
    body = {
        "target_ids": [file["file_id"] for file in targets],
        "reference_ids": [file["file_id"] for file in references],
    }
    return server.client.post(f"{API}/jobs", headers={**MARKER, "Idempotency-Key": key}, json=body)


def upload(server: Server, names=NAMES, references: int = 2) -> SimpleNamespace:
    """Three mixes by default and as many references, all short and different."""
    mixes = [server.api.upload(name, wav_bytes(4, seed=number)) for number, name in enumerate(names, start=1)]
    refs = [
        server.api.upload(f"reference-{number}.wav", wav_bytes(4 + number, seed=20 + number))
        for number in range(references)
    ]
    return SimpleNamespace(mixes=mixes, refs=refs)


def held(server: Server, album: ModuleType) -> SimpleNamespace:
    """A job whose first mix is done and whose second mix stays where the test can see it."""
    server.jobs.worker, server.jobs.analyzer = album.hold_second, album.scan
    files = upload(server)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    status = server.api.at_item(job_id, 1, "running", "matching_eq")
    return SimpleNamespace(files=files, job_id=job_id, status=status)


def finished(server: Server, album: ModuleType, key: str = "key") -> dict:
    server.jobs.worker, server.jobs.analyzer = album.finish, album.scan
    files = upload(server)
    return server.api.settled(server.api.start(files.mixes, files.refs, key)["job_id"])


def archive_of(server: Server, link: str) -> tuple[list[str], list[bytes]]:
    response = server.client.get(link)
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        return archive.namelist(), [archive.read(entry) for entry in archive.infolist()]


def job_files(server: Server, job_id: str) -> list[str]:
    """Every file of a job folder on disk, by its path below the folder."""
    folder = server.data / "jobs" / job_id
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())


def test_the_first_mix_downloads_while_the_second_runs_and_the_third_waits(server: Server, album: ModuleType) -> None:
    current = held(server, album)
    first, second, third = current.status["items"]
    client = server.client
    assert current.status["state"] == "running" and current.status["stage"] == "mastering"
    assert not {"reference_index", "reference_id", "expires_at", "zip", "error"} & current.status.keys()
    assert set(first) == {"target_id", "state", *OUTPUTS} and first["state"] == "done"
    assert second == {"target_id": current.files.mixes[1]["file_id"], "state": "running", "stage": "matching_eq"}
    assert third == {"target_id": current.files.mixes[2]["file_id"], "state": "queued"}
    for kind in OUTPUTS:
        response = client.get(first[kind])
        assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
        assert response.content == stand_in(OUTPUT_FILES[kind])
    # The second mix is half written: its files are on disk, but the server has not listed them
    assert (server.data / "jobs" / current.job_id / "02" / "master-16.wav").read_bytes() == b"still being written"
    assert client.get(hidden_link(server, current.job_id)).content == stand_in(OUTPUT_FILES["wav16"])
    for index in (1, 2):
        assert client.get(hidden_link(server, current.job_id, index)).status_code == 404
    # Another session gets nothing of the running job, not even by a link that was really given out
    stranger = Api(TestClient(server.app, base_url=BASE))
    assert stranger.client.get(f"{API}/jobs/{current.job_id}").status_code == 404
    for kind in OUTPUTS:
        assert stranger.client.get(first[kind]).status_code == 404


@pytest.mark.parametrize(("analyzer", "place"), [("hold_first_reference", 1), ("hold_second_reference", 2)])
def test_while_the_references_are_analyzed_the_job_names_the_one_it_reads(
    server: Server, album: ModuleType, analyzer: str, place: int
) -> None:
    server.jobs.analyzer = getattr(album, analyzer)
    files = upload(server)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    status = server.api.at_reference(job_id, place)
    assert status == {
        "job_id": job_id,
        "state": "running",
        "stage": "analyzing",
        "reference_count": 2,
        "reference_index": place,
        "reference_id": files.refs[place - 1]["file_id"],
        "settings": DEFAULTS,
        "items": [{"target_id": file["file_id"], "state": "queued"} for file in files.mixes],
    }


def test_cancel_during_the_second_mix_keeps_the_first_and_stops_the_rest(server: Server, album: ModuleType) -> None:
    current = held(server, album)
    api, client = server.api, server.client
    assert api.cancel(current.job_id)["state"] in ("cancelling", "cancelled")
    status = api.settled(current.job_id)
    assert status["state"] == "cancelled" and "error" not in status and status["expires_at"] is not None
    assert [item["state"] for item in status["items"]] == ["done", "cancelled", "cancelled"]
    assert status["items"][1:] == [
        {"target_id": file["file_id"], "state": "cancelled"} for file in current.files.mixes[1:]
    ]
    first = status["items"][0]
    for kind in OUTPUTS:
        assert client.get(first[kind]).content == stand_in(OUTPUT_FILES[kind])
    assert archive_of(server, status["zip"]) == (
        ["01 - one (Matchering 16-bit).wav", "01 - one (Matchering 24-bit).wav"],
        [stand_in(OUTPUT_FILES[kind]) for kind in MASTERS],
    )
    # Nothing of the stopped mix is left to download, and its half-written files are gone
    assert client.get(hidden_link(server, current.job_id, 1)).status_code == 404
    assert job_files(server, current.job_id) == [
        "01/master-16.wav",
        "01/master-24.wav",
        "01/preview-result.wav",
        "01/preview-target.wav",
        "masters.zip",
        "profile.mgprofile",
    ]
    # Cancelling again is safe and changes nothing
    assert api.cancel(current.job_id) == status


def test_cancel_during_the_analysis_ends_the_job_before_any_mix_starts(
    server: Server, album: ModuleType, idle: Worker
) -> None:
    server.jobs.worker, server.jobs.analyzer = idle, album.hold_first_reference
    files = upload(server)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    server.api.at_reference(job_id, 1)
    assert server.api.cancel(job_id)["state"] in ("cancelling", "cancelled")
    status = server.api.settled(job_id)
    assert status["state"] == "cancelled" and "error" not in status
    assert status["items"] == [{"target_id": file["file_id"], "state": "cancelled"} for file in files.mixes]
    assert gone(server, f"jobs/{job_id}") and starts(server) == []


def test_a_queued_album_is_cancelled_without_a_process(server: Server, album: ModuleType, idle: Worker) -> None:
    api = server.api
    server.jobs.analyzer = album.scan
    files = upload(server)
    server.jobs.worker = idle
    running = api.start(files.mixes[0], files.refs[0], "running")["job_id"]
    api.at_stage(running, "loading")
    server.jobs.worker = album.finish
    waiting = api.start(files.mixes, files.refs, "waiting")["job_id"]
    assert api.status(waiting) == {
        "job_id": waiting,
        "state": "queued",
        "settings": DEFAULTS,
        "items": [{"target_id": file["file_id"], "state": "queued"} for file in files.mixes],
    }
    status = api.cancel(waiting)
    assert status["state"] == "cancelled" and status["expires_at"] is not None
    assert [item["state"] for item in status["items"]] == ["cancelled"] * 3
    assert gone(server, f"jobs/{waiting}")
    assert api.status(running)["state"] == "running" and len(server.jobs) == 2


def test_one_mix_failing_with_a_library_code_leaves_the_others_and_the_archive(
    server: Server, album: ModuleType
) -> None:
    server.jobs.worker, server.jobs.analyzer = album.fail_second, album.scan
    files = upload(server)
    status = server.api.settled(server.api.start(files.mixes, files.refs)["job_id"])
    assert status["state"] == "partial" and "error" not in status
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("failed", {"code": 4005, "message": library_message(4005)}),
        ("done", None),
    ]
    # The failed mix has no files on disk and no link; the archive skips it and keeps the order
    assert server.client.get(hidden_link(server, status["job_id"], 1)).status_code == 404
    names, contents = archive_of(server, status["zip"])
    assert names == [
        f"0{number} - {name[:-4]} (Matchering {bits}-bit).wav"
        for number, name in ((1, "one.wav"), (3, "three.wav"))
        for bits in (16, 24)
    ]
    assert contents == [stand_in(OUTPUT_FILES[kind]) for kind in MASTERS] * 2
    assert not [path.name for path in (server.data / "jobs" / status["job_id"] / "02").iterdir()]


def test_a_mix_whose_worker_dies_fails_and_the_job_goes_on(server: Server, album: ModuleType) -> None:
    server.jobs.worker, server.jobs.analyzer = album.die_second, album.scan
    files = upload(server)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    status = server.api.settled(job_id)
    assert status["state"] == "partial"
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("failed", {"message": INTERRUPTED}),
        ("done", None),
    ]
    assert server.jobs.process is None and "error" not in status
    # The half-written files of the dead worker are gone
    assert not list((server.data / "jobs" / job_id / "02").iterdir())
    # The next job is not held up by it
    server.jobs.worker = album.finish
    assert server.api.settled(server.api.start(files.mixes, files.refs, "next")["job_id"])["state"] == "done"


def test_a_reference_that_fails_the_analysis_fails_the_job_and_names_the_file(
    server: Server, album: ModuleType, idle
) -> None:
    server.jobs.worker, server.jobs.analyzer = idle, album.fail_second_reference
    files = upload(server)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    status = server.api.settled(job_id)
    assert status["state"] == "failed" and status["expires_at"] is not None
    assert status["error"] == {
        "code": 4109,
        "message": library_message(4109),
        "reference_id": files.refs[1]["file_id"],
    }
    assert [item["state"] for item in status["items"]] == ["cancelled"] * 3
    assert "zip" not in status and gone(server, f"jobs/{job_id}")
    # Nothing was mastered with the remaining reference alone
    assert starts(server) == []


def test_an_analysis_process_that_dies_fails_the_job(server: Server, album: ModuleType, idle: Worker) -> None:
    server.jobs.worker, server.jobs.analyzer = idle, album.die_reference
    files = upload(server)
    status = server.api.settled(server.api.start(files.mixes, files.refs)["job_id"])
    assert status["state"] == "failed"
    assert status["error"] == {"message": INTERRUPTED}
    assert [item["state"] for item in status["items"]] == ["cancelled"] * 3
    assert starts(server) == []


@pytest.mark.parametrize("analyzer", ["scan_without_profile", "scan_and_die"])
def test_an_analysis_that_says_done_without_a_usable_profile_fails_the_job(
    server: Server, album: ModuleType, idle: Worker, analyzer: str
) -> None:
    # What it left and how it left must agree, whatever its last message says
    server.jobs.worker, server.jobs.analyzer = idle, getattr(album, analyzer)
    files = upload(server)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    status = server.api.settled(job_id)
    assert status["state"] == "failed" and status["error"] == {"message": INTERRUPTED}
    assert [item["state"] for item in status["items"]] == ["cancelled"] * 3
    assert gone(server, f"jobs/{job_id}") and starts(server) == []


def test_a_disk_that_fills_up_before_the_analysis_ends_the_job(server: Server, album: ModuleType, idle: Worker) -> None:
    api, space = server.api, server.space
    server.jobs.worker = idle
    files = upload(server)
    running = api.start(files.mixes[0], files.refs[0], "running")["job_id"]
    api.at_stage(running, "loading")
    # The disk fills up while the album waits behind another job
    server.jobs.analyzer = album.scan
    waiting = api.start(files.mixes, files.refs, "waiting")["job_id"]
    space.free = 0
    with processes_of(server) as started:
        api.cancel(running)
        status = api.settled(waiting)
    assert status["state"] == "failed" and status["error"] == {"message": NO_SPACE}
    assert [item["state"] for item in status["items"]] == ["cancelled"] * 3
    # Not one process was started for it, and nothing of it is left
    assert started == []
    assert gone(server, f"jobs/{waiting}")


def test_a_cancel_while_the_archive_is_written_changes_nothing(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = album.finish, album.scan
    entered, go = threading.Event(), threading.Event()
    original = server.storage.pack

    def slow(folder, entries, stopping):
        entered.set()
        assert go.wait(10)
        return original(folder, entries, stopping)

    monkeypatch.setattr(server.storage, "pack", slow)
    files = upload(server)
    job_id = api.start(files.mixes, files.refs)["job_id"]
    assert entered.wait(10)
    # Every mix is over: there is nothing left that a cancel could still stop
    answer = api.cancel(job_id)
    assert answer["state"] == "running" and answer["stage"] == "packaging"
    go.set()
    status = api.settled(job_id)
    assert status["state"] == "done" and "zip" in status and "error" not in status
    assert archive_of(server, status["zip"])[0][0] == "01 - one (Matchering 16-bit).wav"


def test_stopping_the_server_while_the_archive_is_written_leaves_no_half_of_it(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = album.finish, album.scan
    entered = threading.Event()
    original = server.storage.pack

    def slow(folder, entries, stopping):
        # The real packing, once the server itself says that it is closing
        entered.set()
        deadline = time.monotonic() + 10
        while not stopping() and time.monotonic() < deadline:
            time.sleep(0.005)
        return original(folder, entries, stopping)

    monkeypatch.setattr(server.storage, "pack", slow)
    files = upload(server)
    job_id = api.start(files.mixes, files.refs)["job_id"]
    assert entered.wait(10)
    closing = threading.Thread(target=server.jobs.stop)
    closing.start()
    closing.join(15)
    assert not closing.is_alive()
    status = api.status(job_id)
    # Every mix is done and stays; the archive that was under way is neither finished nor left half-written
    assert status["state"] == "done" and "zip" not in status and "error" not in status
    for kind in OUTPUTS:
        assert server.client.get(status["items"][1][kind]).content == stand_in(OUTPUT_FILES[kind])
    assert not [name for name in job_files(server, job_id) if name.startswith("masters.zip")]


@pytest.mark.parametrize("worker", ["whole_then_die", "done_and_stay"])
def test_whole_files_do_not_count_when_the_worker_does_not_leave_well(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch, worker: str
) -> None:
    # The same files and the same last message as a success: only the exit of the worker is wrong
    monkeypatch.setattr(jobs_module, "EXIT_TIMEOUT", 0.3)
    server.jobs.worker = getattr(album, worker)
    api = server.api
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    with processes_of(server) as started:
        status = api.settled(api.start(mix, reference)["job_id"])
    assert status["state"] == "failed"
    assert status["items"] == [{"target_id": mix["file_id"], "state": "failed", "error": {"message": INTERRUPTED}}]
    assert len(started) == 1 and started[0].exitcode != 0 and not started[0].is_alive()
    assert gone(server, f"jobs/{status['job_id']}")


def test_without_room_the_job_is_refused_before_the_queue_and_the_key_stays_free(
    server: Server, album: ModuleType
) -> None:
    files = upload(server)
    server.space.free = 0
    refused = post(server, files.mixes, files.refs)
    assert refused.status_code == 507
    assert list(refused.json()) == ["code", "message"] and refused.json()["code"] == "not_enough_space"
    asked_for = re.fullmatch(
        r"Not enough disk space on the server\. This job needs (\d+) MiB free, reserve included\. "
        r"Free up some space and try again\.",
        refused.json()["message"],
    )
    assert asked_for is not None
    asked = int(asked_for[1]) * 1024 * 1024
    assert len(server.jobs) == 0 and not list(server.data.joinpath("jobs").iterdir())
    # Exactly the free space it named is enough: the reserve is in that number, so nobody frees it and is refused again
    server.space.free = asked
    server.jobs.worker, server.jobs.analyzer = album.finish, album.scan
    status = server.api.settled(server.api.start(files.mixes, files.refs)["job_id"])
    assert status["state"] == "done"
    # What the job takes fits in what was asked for
    taken = sum(path.stat().st_size for path in (server.data / "jobs" / status["job_id"]).rglob("*") if path.is_file())
    assert taken < asked


def test_a_retry_of_the_same_request_returns_its_job_whatever_the_disk_says_now(
    server: Server, album: ModuleType
) -> None:
    current = held(server, album)
    server.space.free = 0
    assert server.api.start(current.files.mixes, current.files.refs) == {"job_id": current.job_id, "state": "running"}
    assert len(server.jobs) == 1


def test_a_disk_that_fills_up_under_the_job_stops_it_and_keeps_what_is_done(server: Server, album: ModuleType) -> None:
    api, space = server.api, server.space
    server.jobs.worker, server.jobs.analyzer = album.cut_second, album.scan
    files = upload(server)
    job_id = api.start(files.mixes, files.refs)["job_id"]
    assert api.at_item(job_id, 1, "running", "exporting")["items"][0]["state"] == "done"
    # The disk is full from now on; the writer of the second mix ends with what it managed to write
    space.free = 0
    (server.data / "release").write_text("go", encoding="utf-8")
    status = api.settled(job_id)
    assert status["state"] == "partial"
    assert status["error"] == {"message": NO_SPACE}
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("failed", {"message": NO_SPACE}),
        ("cancelled", None),
    ]
    assert "zip" not in status
    first = status["items"][0]
    for kind in OUTPUTS:
        assert server.client.get(first[kind]).content == stand_in(OUTPUT_FILES[kind])
    # The cut files and a possible half-written archive are gone
    assert [name for name in job_files(server, job_id) if not name.startswith("01/")] == ["profile.mgprofile"]
    # Once there is room again, the next job works
    space.free = PLENTY
    server.jobs.worker = album.finish
    assert api.settled(api.start(files.mixes, files.refs, "next")["job_id"])["state"] == "done"


@pytest.mark.parametrize(
    ("room", "how", "message"),
    [
        (PLENTY, "replaced", NO_ARCHIVE),
        (0, "room", NO_ARCHIVE_DISK),
        (PLENTY, "real", NO_ARCHIVE),
        (PLENTY, "unknown", NO_ARCHIVE),
        (PLENTY, "unknown_after_write", NO_ARCHIVE),
    ],
    ids=["write", "disk", "real", "unknown", "unknown_after_write"],
)
def test_an_archive_that_cannot_be_written_costs_no_master(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch, room: int, how: str, message: str
) -> None:
    files = upload(server)
    server.jobs.worker, server.jobs.analyzer = album.wait_last, album.scan

    def unavailable(path: str) -> int:
        raise OSError("test: free space is unavailable")

    def failing(folder, entries, stopping):
        if how == "unknown_after_write":
            monkeypatch.setattr(server.storage, "free", unavailable)
        raise OSError(errno.ENOSPC, "No space left on device")

    if how in ("replaced", "unknown_after_write"):
        monkeypatch.setattr(server.storage, "pack", failing)
    job_id = server.api.start(files.mixes, files.refs)["job_id"]
    server.api.at_item(job_id, 2, "running", "loading")
    if how == "unknown":
        monkeypatch.setattr(server.storage, "free", unavailable)
    if how == "real":
        # A folder sits where the archive is written: the real packing fails and has to clean up after itself
        (server.data / "jobs" / job_id / "masters.zip.part").mkdir()
    # The disk runs out while the last mix is still being written, so only the archive misses its room
    server.space.free = room
    (server.data / "release").write_text("go", encoding="utf-8")
    status = server.api.settled(job_id)
    assert status["state"] == "done" and status["error"] == {"message": message} and "zip" not in status
    for item in status["items"]:
        for kind in OUTPUTS:
            assert server.client.get(item[kind]).content == stand_in(OUTPUT_FILES[kind])
    assert not [name for name in job_files(server, job_id) if name.startswith("masters.zip")]
    assert not (server.data / "jobs" / job_id / "masters.zip.part").exists()


def test_what_one_job_may_hold_is_checked_before_anything_is_pinned(tight: Server, album: ModuleType) -> None:
    api, client = tight.api, tight.client
    wide = [api.upload(f"mix-{number}.wav", wav_bytes(4, seed=number, channels=2)) for number in (1, 2, 3)]
    refs = [
        api.upload("r.wav", wav_bytes(4, seed=9, channels=2)),
        api.upload("s.wav", wav_bytes(4, seed=8, channels=2)),
    ]
    kept = [
        api.upload(f"reference-{number}.wav", wav_bytes(2.5, seed=30 + number, channels=2, subtype="FLOAT"))
        for number in range(3)
    ]
    refused = [
        (wide, refs, "too_many_files", "A job can include up to 4 files, counting both mixes and references."),
        (wide[:1], refs, "decoded_too_large", "The decoded audio exceeds 8 MiB in total."),
        (wide[:1], kept, "album_too_large", "The combined file size exceeds 3 MiB."),
    ]
    session = tight.storage.session(client.cookies.get(COOKIE))
    assert session is not None
    for targets, references, code, message in refused:
        response = post(tight, targets, references)
        assert (response.status_code, response.json()) == (422, {"code": code, "message": message})
        assert len(tight.jobs) == 0 and not list(tight.data.joinpath("jobs").iterdir())
        assert sum(file.pins for file in session.files.values()) == 0
    # The key of a refused request was never taken
    tight.jobs.worker, tight.jobs.analyzer = album.finish, album.scan
    assert post(tight, wide[:1], refs[:1]).status_code == 202


def test_an_expired_file_is_still_a_404_when_the_job_also_breaks_a_limit(tight: Server) -> None:
    api, clock = tight.api, tight.clock
    old = api.upload("old.wav", wav_bytes(4, seed=1))
    # The session stays awake while the first upload runs out of time
    clock.skip(300)
    fresh = [api.upload(f"reference-{number}.wav", wav_bytes(4, seed=20 + number, channels=2)) for number in range(3)]
    clock.skip(301)
    # Together they decode to more than this server takes, but a file that is gone is said first
    response = post(tight, [old], fresh)
    assert (response.status_code, response.json()) == (
        404,
        {"code": "unknown_file", "message": "The mix or reference is missing or has expired. Upload it again."},
    )
    assert len(tight.jobs) == 0


def test_a_file_that_expires_between_admission_and_pinning_makes_no_job(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = server.clock
    files = upload(server, references=1)
    # Five minutes later the session is awake, and its files are half a minute from running out of time
    clock.skip(300)
    original = server.storage.admit

    def late(session, *args):
        taken = original(session, *args)
        # The files run out of time right after the check of the whole job
        clock.skip(301)
        return taken

    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    monkeypatch.setattr(server.storage, "admit", late)
    response = post(server, files.mixes, files.refs)
    assert response.status_code == 404 and len(server.jobs) == 0
    assert not list(server.data.joinpath("jobs").iterdir())
    assert sum(file.pins for file in session.files.values()) == 0


def test_the_same_key_returns_the_same_job_only_for_the_same_lists_in_the_same_order(
    server: Server, idle: Worker, album: ModuleType
) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = idle, album.scan
    files = upload(server, references=2)
    a, b, c = files.mixes
    r, s = files.refs
    first = api.start([a, b], [r, s], "double-click")
    again = api.start([a, b], [r, s], "double-click")
    assert again["job_id"] == first["job_id"]
    for targets, references in (([b, a], [r, s]), ([a], [r, s]), ([a, b, c], [r, s]), ([a, b], [s, r]), ([a, b], [r])):
        assert post(server, targets, references, "double-click").status_code == 409
    assert len(server.jobs) == 1


def test_the_retrieval_period_starts_when_the_whole_job_ends(server: Server, album: ModuleType) -> None:
    current = held(server, album)
    api, client, clock = server.api, server.client, server.clock
    assert "expires_at" not in api.status(current.job_id)
    # The first mix has been ready for five minutes when the job ends
    clock.skip(300)
    api.cancel(current.job_id)
    status = api.settled(current.job_id)
    assert status["items"][0]["state"] == "done"
    assert datetime.fromisoformat(status["expires_at"]) == datetime.fromtimestamp(clock.now + 600, UTC)
    clock.skip(599)
    assert client.get(status["items"][0]["wav16"]).status_code == 200
    clock.skip(2)
    # A mix that was ready earlier leaves together with the job it belongs to
    assert client.get(status["items"][0]["wav16"]).status_code == 404
    assert client.get(status["zip"]).status_code == 404


def test_the_archive_belongs_to_its_session(server: Server, album: ModuleType) -> None:
    status = finished(server, album)
    stranger = Api(TestClient(server.app, base_url=BASE))
    assert stranger.client.get(status["zip"]).status_code == 404
    assert stranger.client.get(status["items"][0]["wav16"]).status_code == 404


def test_stopping_the_server_in_the_middle_of_an_album_leaves_nothing_running(
    server: Server, album: ModuleType
) -> None:
    current = held(server, album)
    # A second album waits behind the first one
    waiting = server.api.start(current.files.mixes, current.files.refs, "waiting")["job_id"]
    assert [item["state"] for item in server.api.status(waiting)["items"]] == ["queued"] * 3
    worker = server.jobs.process
    server.jobs.stop()
    assert worker is not None and not worker.is_alive() and server.jobs.process is None
    assert not [thread.name for thread in threading.enumerate() if thread.name == "matchering-web-jobs"]
    status = server.api.status(current.job_id)
    assert status["state"] == "cancelled" and "zip" not in status and "error" not in status
    assert [item["state"] for item in status["items"]] == ["done", "cancelled", "cancelled"]
    for kind in OUTPUTS:
        assert server.client.get(status["items"][0][kind]).content == stand_in(OUTPUT_FILES[kind])
    # No mix of the waiting job stays queued, and nothing of it is left behind
    status = server.api.status(waiting)
    assert status["state"] == "cancelled" and status["expires_at"] is not None
    assert [item["state"] for item in status["items"]] == ["cancelled"] * 3
    assert gone(server, f"jobs/{waiting}")


def test_a_cancel_whose_archive_cannot_be_written_is_still_a_cancel(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = held(server, album)

    def failing(folder, entries, stopping):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(server.storage, "pack", failing)
    server.api.cancel(current.job_id)
    status = server.api.settled(current.job_id)
    # The client stopped the job, and the missing archive is only noted next to it
    assert status["state"] == "cancelled" and status["error"] == {"message": NO_ARCHIVE} and "zip" not in status
    for kind in OUTPUTS:
        assert server.client.get(status["items"][0][kind]).content == stand_in(OUTPUT_FILES[kind])


def test_a_zip_download_that_breaks_off_closes_the_file_and_leaves_it_whole(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Small pieces, so that a client that leaves after the first one really cuts the download short
    monkeypatch.setattr(app_module, "DOWNLOAD_CHUNK", 100)
    status = finished(server, album)
    opened: list = []
    original = server.storage.open_output

    def spy(folder: Any, output_id: str) -> Any:
        handle, output = original(folder, output_id)
        opened.append(handle)
        return handle, output

    monkeypatch.setattr(server.storage, "open_output", spy)
    with processes_of(server) as started:
        whole_zip = server.client.get(status["zip"]).content
        assert len(opened) == 1 and opened[0].closed
        with server.client.stream("GET", status["zip"]) as response:
            assert response.status_code == 200
            next(response.iter_bytes())
        assert len(opened) == 2 and opened[1].closed
        assert server.client.get(status["zip"]).content == whole_zip
        assert server.client.get(status["items"][1]["wav24"]).content == stand_in("master-24.wav")
    # Downloading again starts no process: nothing is mastered twice
    assert started == []
    # No handle holds the file later, so the cleanup of the job can remove it
    server.clock.skip(300)
    assert server.api.status(status["job_id"])["zip"] == status["zip"]
    server.clock.skip(301)
    assert server.client.get(status["zip"]).status_code == 404
    server.jobs.sweep()
    assert gone(server, f"jobs/{status['job_id']}")


def test_archive_names_are_unique_and_safe_whatever_the_upload_names_say(tmp_path: Path, album: ModuleType) -> None:
    # Eighty characters of three bytes each are 240 bytes before the number and the suffix are added,
    # and seventy-two are the most that fit beside the longest suffix, the one of the float master
    ideographs = "\u97f3" * 80
    eight = "\u97f3" * 72
    for server in serve(tmp_path, max_files=12):
        server.jobs.worker, server.jobs.analyzer = album.finish, album.scan
        names = [
            "..\\..\\evil:name?.wav",
            "mix.wav",
            "mix.wav",
            "  .  ",
            f"{SONG}.wav",
            "a" * 150 + ".wav",
            f"{ideographs}.wav",
            f"{ideographs}.wav",
            f"{SONG * 40}.wav",
        ]
        files = upload(server, names=names, references=1)
        status = server.api.settled(server.api.start(files.mixes, files.refs)["job_id"])
        assert status["state"] == "done"
        stems = ["evilname", "mix", "mix", "track", SONG, "a" * 80, eight, eight, SONG * 16]
        shown = archive_of(server, status["zip"])[0]
        assert shown == [
            f"{number:02d} - {stem} (Matchering {bits}-bit).wav"
            for number, stem in enumerate(stems, start=1)
            for bits in (16, 24)
        ]
        assert len(set(shown)) == len(shown)
        # A desktop counts bytes: every name in the archive, and every name of a download, fits 255 of them
        assert max(len(name.encode("utf-8")) for name in shown) <= 255
        downloads = []
        for item in status["items"]:
            for kind in OUTPUTS:
                offered = server.client.get(item[kind]).headers["content-disposition"]
                downloads.append(unquote(offered.split("filename*=utf-8''")[1]))
        assert max(len(name.encode("utf-8")) for name in downloads) <= 255


def upload_of(server: Server, data: bytes, name: str = "mix.wav"):
    return server.client.post(f"{API}/files", headers=MARKER, files={"file": (name, data, "audio/wav")})


def kept(server: Server, data: bytes, name: str = "mix.wav") -> bool:
    response = upload_of(server, data, name)
    assert response.status_code == 201, response.text
    return True


def test_an_upload_on_a_full_disk_is_refused_and_leaves_nothing(server: Server) -> None:
    data = wav_bytes(4, seed=1)
    server.space.free = 0
    response = upload_of(server, data)
    assert (response.status_code, response.json()) == (507, {"code": "not_enough_space", "message": DISK_FULL})
    assert stored(server) == []
    server.space.free = PLENTY
    assert kept(server, data)


@pytest.mark.parametrize("free_above_the_reserve", [1, 100_000])
def test_an_upload_that_would_eat_into_the_reserve_is_refused(server: Server, free_above_the_reserve: int) -> None:
    data = wav_bytes(2, seed=3)
    # The reserve is a line for the writes of the server: an upload may not cross it, however small the room left is
    server.space.free = server.reserve + free_above_the_reserve
    response = upload_of(server, data, "sample.wav")
    assert (response.status_code, stored(server)) == (507, [])
    assert response.json()["code"] == "not_enough_space"


def test_the_claims_of_finished_uploads_are_given_back(server: Server) -> None:
    # A mebibyte and a half above the reserve, as if other programs kept the free space where it is
    server.space.free = server.reserve + int(1.5 * MB)
    data = wav_bytes(4, seed=1, channels=2)
    for number in range(3):
        assert kept(server, data, f"{number}.wav")


class Pieces:
    """A source that hands out its pieces one by one and waits for the test before the last one."""

    def __init__(self, go: threading.Event, *pieces: bytes) -> None:
        self.pieces, self.parked, self.go = list(pieces), threading.Event(), go

    def read(self, size: int) -> bytes:
        if len(self.pieces) == 1:
            self.parked.set()
            assert self.go.wait(10)
        return self.pieces.pop(0) if self.pieces else b""


def test_an_upload_is_refused_when_another_one_used_the_room_meanwhile(server: Server) -> None:
    storage = server.storage
    session = storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    # What is free follows what is on the disk: two mebibytes above the reserve, less every byte written
    storage.free = lambda path: server.reserve + 2 * MB - used(server)
    go = threading.Event()
    # Junk in two pieces: this upload is refused before anyone looks at what it is
    source = Pieces(go, bytes(MB), bytes(MB))
    outcomes: list[Rejected | File | None] = []

    def run() -> None:
        try:
            outcomes.append(storage.add_file(session, source, "first.wav"))
        except Rejected as error:
            outcomes.append(error)

    first = threading.Thread(target=run)
    first.start()
    assert source.parked.wait(10)
    # A second upload fits in what is left next to the first piece
    assert kept(server, wav_bytes(4, seed=1, channels=2), "second.wav")
    go.set()
    first.join(10)
    # The second piece of the first upload does not: the second upload used that room
    refusals = [outcome for outcome in outcomes if isinstance(outcome, Rejected)]
    assert len(outcomes) == len(refusals) == 1
    assert refusals[0].status == 507 and refusals[0].code == "not_enough_space"
    assert sorted(path.name for path in (server.data / "files").iterdir()) == list(session.files)
    assert used(server) <= 2 * MB


def test_an_upload_counts_what_a_running_upload_has_claimed_and_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first upload takes more than one piece of a mebibyte, which this server may decode
    for server in serve(tmp_path, max_decoded_bytes=8 * MB):
        claims_of_a_running_upload(server, monkeypatch)


def claims_of_a_running_upload(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = server.storage
    session = storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    server.space.free = server.reserve + int(1.5 * MB)
    parked, go = threading.Event(), threading.Event()
    real = storage._unclaim
    calls: list[int] = []

    def parking(size: int) -> None:
        # The first piece of the running upload is written, and its claim is still not given back
        if not calls:
            calls.append(size)
            parked.set()
            assert go.wait(10)
        real(size)

    monkeypatch.setattr(storage, "_unclaim", parking)
    outcomes: list[Rejected | File | None] = []

    def run() -> None:
        try:
            outcomes.append(storage.add_file(session, io.BytesIO(wav_bytes(7, seed=1, channels=2)), "first.wav"))
        except Rejected as error:
            outcomes.append(error)

    first = threading.Thread(target=run)
    first.start()
    assert parked.wait(10)
    # A whole mebibyte above the reserve is free, but the running upload has claimed it and is about to use it
    with pytest.raises(Rejected) as refused:
        storage.add_file(session, io.BytesIO(wav_bytes(4, seed=2, channels=2)), "second.wav")
    assert refused.value.status == 507 and refused.value.code == "not_enough_space"
    go.set()
    first.join(10)
    assert isinstance(outcomes[0], File)
    assert kept(server, wav_bytes(4, seed=2, channels=2), "second.wav")


def used(server: Server) -> int:
    """Bytes that uploads have on the disk so far."""
    return sum(path.stat().st_size for path in (server.data / "files").iterdir())


def test_an_upload_the_disk_refuses_while_it_is_spooled_is_a_507_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The multipart parser spools the file before the route runs, and the disk may refuse that spool file."""
    made: list[Any] = []
    real = tempfile.TemporaryFile

    def spool(*args: Any, **options: Any) -> Any:
        handle = real(*args, **options)
        made.append(handle)

        def failing(data: Any) -> Any:
            # The spool file is made, and the disk refuses the first bytes that go into it
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(handle, "write", failing)
        return handle

    monkeypatch.setattr(tempfile, "TemporaryFile", spool)
    payload = wav_bytes(6, seed=2, channels=2)
    assert MB < len(payload) < 2 * MB
    for instance in serve(tmp_path, max_upload_bytes=2 * MB, max_decoded_bytes=8 * MB):
        response = upload_of(instance, payload, "sample.wav")
        assert (response.status_code, response.json(), stored(instance)) == (
            507,
            {"code": "not_enough_space", "message": DISK_FULL},
            [],
        ), response.text
        # The parser closed the spool file it had made, so nothing of this upload stays in the temporary folder
        assert made and all(handle.closed for handle in made)


def test_an_upload_that_fails_while_it_is_spooled_for_another_reason_keeps_its_400(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.formparsers import SpooledTemporaryFile

    def refused(self: Any) -> None:
        raise OSError(errno.EACCES, "test: a folder that may not be written")

    monkeypatch.setattr(SpooledTemporaryFile, "rollover", refused)
    payload = wav_bytes(6, seed=2, channels=2)
    for instance in serve(tmp_path, max_upload_bytes=2 * MB, max_decoded_bytes=8 * MB):
        response = upload_of(instance, payload, "sample.wav")
        assert (response.status_code, response.json(), stored(instance)) == (
            400,
            {"detail": "There was an error parsing the body"},
            [],
        ), response.text


def test_the_answers_of_the_api_that_are_not_about_disk_space_are_what_they_were(server: Server) -> None:
    client = server.client
    unknown = client.get("/nowhere")
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "Not Found"})
    method = client.put(f"{API}/session", headers=MARKER)
    assert (method.status_code, method.json()) == (405, {"detail": "Method Not Allowed"})
    # A form with two files is broken in the eyes of the parser: it keeps its 400 about the body
    data = wav_bytes(1, seed=1)
    two = client.post(f"{API}/files", headers=MARKER, files=[("file", ("a.wav", data)), ("file", ("b.wav", data))])
    assert two.status_code == 400 and list(two.json()) == ["detail"]


class RunningOut:
    """A source that hands out its first half and then fails the way a write on a full disk does."""

    def __init__(self, data: bytes, entered: threading.Event, go: threading.Event) -> None:
        self.data, self.entered, self.go = data, entered, go

    def read(self, size: int) -> bytes:
        if self.data:
            data, self.data = self.data[: size // 2], b""
            return data
        self.entered.set()
        assert self.go.wait(10)
        raise OSError(errno.ENOSPC, "No space left on device")


def test_two_uploads_at_once_that_run_out_of_disk_both_leave_nothing_behind(server: Server) -> None:
    data = wav_bytes(4, seed=2)
    entered = [threading.Event(), threading.Event()]
    go = threading.Event()
    outcomes: list[Rejected | File | None] = []
    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None

    def run(number: int) -> None:
        try:
            outcomes.append(server.storage.add_file(session, RunningOut(data, entered[number], go), f"{number}.wav"))
        except Rejected as error:
            outcomes.append(error)

    threads = [threading.Thread(target=run, args=(number,)) for number in (0, 1)]
    for thread in threads:
        thread.start()
    for event in entered:
        assert event.wait(10)
    # Both passed the check at the start, and each of them already wrote half of its file
    assert len([name for name in os.listdir(server.data / "files") if name.endswith(".part")]) == 2
    server.space.free = 0
    go.set()
    for thread in threads:
        thread.join(10)
    refusals = [outcome for outcome in outcomes if isinstance(outcome, Rejected)]
    assert len(refusals) == 2 and all(error.status == 507 and error.code == "not_enough_space" for error in refusals)
    assert stored(server) == [] and len(session.files) == 0
    # With room again the next upload is kept
    server.space.free = PLENTY
    assert server.api.upload("later.wav", data)["name"] == "later.wav"


def slow_start(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Hold the start of the next process where it has no PID yet, until the test lets it go."""
    before, resume = threading.Event(), threading.Event()
    real = BaseProcess.start

    def start(process: BaseProcess) -> None:
        before.set()
        assert resume.wait(15)
        real(process)

    monkeypatch.setattr(BaseProcess, "start", start)
    return before, resume


@pytest.mark.parametrize("step", ["analysis", "mix"])
def test_a_cancel_that_comes_while_a_process_is_starting_is_not_lost(
    server: Server, album: ModuleType, idle: Worker, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    api, jobs = server.api, server.jobs
    # Both workers would hold the queue for a long time if the cancel went missing
    jobs.worker, jobs.analyzer = idle, album.hold_first_reference
    files = upload(server, references=1)
    targets = files.mixes[:2] if step == "analysis" else files.mixes[0]
    before, resume = slow_start(monkeypatch)
    with processes_of(server) as started:
        job_id = api.start(targets, files.refs)["job_id"]
        try:
            assert before.wait(10)
            assert api.cancel(job_id)["state"] == "cancelling"
        finally:
            resume.set()
        status = api.settled(job_id, timeout=5)
    assert status["state"] == "cancelled" and "error" not in status and "zip" not in status
    assert [item["state"] for item in status["items"]] == ["cancelled"] * len(status["items"])
    # The process was stopped as soon as it had a PID, before it could hold on to the queue
    assert len(started) == 1 and started[0].pid is not None and not started[0].is_alive()
    assert jobs.process is None and gone(server, f"jobs/{job_id}")
    # The queue is free again: the next job is mastered
    jobs.worker, jobs.analyzer = album.finish, album.scan
    after = api.settled(api.start(files.mixes[:2], files.refs, "after")["job_id"])
    assert after["state"] == "done"


def test_the_analysis_of_a_job_cancelled_before_it_starts_is_never_started(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, jobs = server.api, server.jobs
    jobs.analyzer = album.hold_first_reference
    files = upload(server, references=1)
    real = jobs._analyze

    def cancelled_first(job: Any) -> None:
        # The client gives up right before the analysis would begin
        api.cancel(job.job_id)
        real(job)

    monkeypatch.setattr(jobs, "_analyze", cancelled_first)
    with processes_of(server) as started:
        status = api.settled(api.start(files.mixes[:2], files.refs)["job_id"])
    assert status["state"] == "cancelled" and "error" not in status
    assert [item["state"] for item in status["items"]] == ["cancelled", "cancelled"]
    assert started == []


def test_a_disk_that_fills_up_between_two_mixes_stops_the_album(server: Server, album: ModuleType) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = album.wait_first, album.scan
    files = upload(server)
    job_id = api.start(files.mixes, files.refs)["job_id"]
    api.at_item(job_id, 0, "running", "loading")
    # Somebody else fills the disk while the first mix is still being written
    server.space.free = 0
    (server.data / "release").write_text("go", encoding="utf-8")
    status = api.settled(job_id)
    # The first mix ends well, the second is never started: there is no room for what it would write
    assert status["state"] == "partial" and status["error"] == {"message": NO_SPACE}
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("cancelled", None),
        ("cancelled", None),
    ]
    assert "zip" not in status
    for kind in OUTPUTS:
        assert server.client.get(status["items"][0][kind]).content == stand_in(OUTPUT_FILES[kind])
    assert [name.split("/")[0] for name in job_files(server, job_id)] == ["01"] * 4 + ["profile.mgprofile"]


def test_a_cancelled_job_does_not_blame_the_disk(server: Server, album: ModuleType) -> None:
    api = server.api
    current = held(server, album)
    server.space.free = 0
    api.cancel(current.job_id)
    status = api.settled(current.job_id)
    # The client stopped the job; that the archive cannot be written for lack of room is said next to it
    assert status["state"] == "cancelled" and "zip" not in status
    assert [item["state"] for item in status["items"]] == ["done", "cancelled", "cancelled"]
    assert status["error"] == {"message": NO_ARCHIVE_DISK}


def test_stopping_the_server_while_a_process_is_starting_stops_it_all_the_same(
    server: Server, idle: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker = idle
    files = upload(server, references=1)
    before, resume = slow_start(monkeypatch)
    with processes_of(server) as started:
        job_id = api.start(files.mixes[0], files.refs[0])["job_id"]
        assert before.wait(10)
        closing = threading.Thread(target=jobs.stop)
        closing.start()
        resume.set()
        closing.join(15)
    assert not closing.is_alive()
    assert not [thread.name for thread in threading.enumerate() if thread.name == "matchering-web-jobs"]
    assert len(started) == 1 and started[0].pid is not None and not started[0].is_alive()
    assert api.status(job_id)["state"] == "cancelled"
    assert gone(server, f"jobs/{job_id}")


@pytest.mark.parametrize("refused", ["track folder", "job folder"])
def test_a_job_folder_the_disk_refuses_is_refused_and_leaves_nothing(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    api = server.api
    songs = [api.upload("song.wav", wav_bytes(1, seed=number)) for number in range(3)]
    real = os.mkdir
    jobs = server.data / "jobs"

    def out_of_space(path: str | Path, *args: Any, **options: Any) -> None:
        place = Path(path)
        # The disk refuses the folder of the second track, below the root of the job, or the root itself
        doomed = (
            place.name == "02" and place.parent.parent == jobs if refused == "track folder" else place.parent == jobs
        )
        if doomed:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(os, "mkdir", out_of_space)
        response = post(server, songs[:2], songs[2:])
    assert (response.status_code, response.json()) == (507, {"code": "not_enough_space", "message": NO_SPACE})
    assert list(jobs.iterdir()) == [] and len(server.jobs) == 0
    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None and sum(file.pins for file in session.files.values()) == 0
    # No key was taken and nothing was pinned: the same request starts the job once the disk can take it
    server.jobs.worker, server.jobs.analyzer = album.finish, album.scan
    again = post(server, songs[:2], songs[2:])
    assert again.status_code == 202, again.text
    assert api.settled(again.json()["job_id"])["state"] == "done"


def test_a_job_folder_that_cannot_be_made_for_another_reason_is_not_blamed_on_the_disk(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.mkdir

    def closed(path: str | Path, *args: Any, **options: Any) -> None:
        if Path(path).parent == server.data / "jobs":
            raise OSError(errno.EACCES, "test: a folder that may not be written")
        real(path, *args, **options)

    monkeypatch.setattr(os, "mkdir", closed)
    client = TestClient(server.app, base_url=BASE, raise_server_exceptions=False)
    client.cookies.update(server.client.cookies)
    files = upload(server, references=1)
    body = {"target_ids": [files.mixes[0]["file_id"]], "reference_ids": [files.refs[0]["file_id"]]}
    response = client.post(f"{API}/jobs", headers={**MARKER, "Idempotency-Key": "closed"}, json=body)
    # A folder that may not be written is an error of the server, not a disk that is full
    assert response.status_code == 500 and len(server.jobs) == 0
    assert list((server.data / "jobs").iterdir()) == []


def test_a_full_disk_stops_the_album_even_though_removing_the_cut_mix_gives_room_back(
    server: Server, album: ModuleType
) -> None:
    api = server.api
    server.jobs.worker, server.jobs.analyzer = album.cut_second, album.scan
    files = upload(server)
    job_id = api.start(files.mixes, files.refs)["job_id"]
    api.at_item(job_id, 1, "running", "exporting")
    cut = server.data / "jobs" / job_id / "02" / "master-16.wav"
    assert cut.exists()
    # The disk is full exactly while the cut files of the second mix are still there
    server.storage.free = lambda path: 0 if cut.exists() else PLENTY
    (server.data / "release").write_text("go", encoding="utf-8")
    status = api.settled(job_id)
    # The reason was fixed before the files went: the third mix is not started, and the first master stays
    assert status["state"] == "partial" and status["error"] == {"message": NO_SPACE}
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("failed", {"message": NO_SPACE}),
        ("cancelled", None),
    ]
    assert not cut.exists()
    for kind in OUTPUTS:
        assert server.client.get(status["items"][0][kind]).content == stand_in(OUTPUT_FILES[kind])
    # With the room back, the archive of the finished mix is written
    assert archive_of(server, status["zip"]) == (
        ["01 - one (Matchering 16-bit).wav", "01 - one (Matchering 24-bit).wav"],
        [stand_in(OUTPUT_FILES[kind]) for kind in MASTERS],
    )


@pytest.mark.parametrize(
    ("analyzer", "line"),
    [
        ("fail_second_reference", "Job {} failed: " + library_message(4109)),
        ("die_reference", "Job {}: the worker ended without a result, exit code 2"),
    ],
)
def test_every_failure_is_logged_once_with_what_really_happened(
    server: Server, album: ModuleType, idle: Worker, caplog: pytest.LogCaptureFixture, analyzer: str, line: str
) -> None:
    caplog.set_level(logging.INFO, logger="matchering_web")
    server.jobs.worker, server.jobs.analyzer = idle, getattr(album, analyzer)
    files = upload(server)
    status = server.api.settled(server.api.start(files.mixes, files.refs)["job_id"])
    assert status["state"] == "failed"
    # One line for one failure: with the text of the library, or with the real exit code of the worker
    lines = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
    assert lines == [line.format(status["job_id"])]


WHOLE = [
    ("stand-in", True),
    ("cut", False),
    ("open riff size", False),
    ("open data size", False),
    ("not a wav", False),
    ("riff of another kind", False),
    ("empty", False),
]


@pytest.mark.parametrize(("kind", "expected"), WHOLE)
def test_only_a_wav_with_every_byte_its_header_promises_is_whole(tmp_path: Path, kind: str, expected: bool) -> None:
    good = stand_in("master-16.wav")
    fmt, data, _ = parts_of(good)
    files = {
        "stand-in": good,
        "cut": good[:-100],
        "open riff size": wave(b"RIFF", [fmt, data], size=0),
        "open data size": wave(b"RIFF", [fmt, b"data" + struct.pack("<I", 0xFFFFFFFF) + data[8:]]),
        "not a wav": b"still being written",
        # Sizes that all agree, a data chunk that is there: only the form type tells that it is no WAV
        "riff of another kind": b"RIFF"
        + struct.pack("<I", 412)
        + b"AVI "
        + b"data"
        + struct.pack("<I", 400)
        + bytes(400),
        "empty": b"",
    }
    path = tmp_path / "out.wav"
    path.write_bytes(files[kind])
    assert whole(str(path)) is expected
    # A file that is not there at all is not whole either
    assert whole(str(tmp_path / "missing.wav")) is False
