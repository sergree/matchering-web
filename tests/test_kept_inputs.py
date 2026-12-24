# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Which uploads stay for Details after a job: those of the finished mixes, and nothing of the others."""

from collections.abc import Callable
from types import ModuleType
from typing import Any

import pytest

from .helpers import Server
from .test_details_queue import session_of, stereo


def first_job_ends_later_than_its_uploads(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the first job end a minute after its uploads, so its results outlive the time of the uploads."""
    retire = server.storage.retire
    moved: list[int] = []

    def late(*args: Any, **options: Any) -> bool:
        if not moved:
            moved.append(1)
            server.clock.skip(60)
        return retire(*args, **options)

    monkeypatch.setattr(server.storage, "retire", late)


def uploads(server: Server) -> tuple[list[dict], list[dict]]:
    api = server.api
    mixes = [api.upload(f"mix-{number}.wav", stereo(number, 2)) for number in (1, 2, 3)]
    return mixes, [api.upload("reference.wav", stereo(9, 2))]


def pins_of(server: Server, files: list[dict]) -> list[int | None]:
    """How many jobs hold each upload; None when the upload is gone from its session."""
    session = session_of(server)
    known = session.files
    return [known[file["file_id"]].pins if file["file_id"] in known else None for file in files]


def on_disk(server: Server, files: list[dict]) -> list[bool]:
    return [(server.data / "files" / file["file_id"]).exists() for file in files]


def uploads_run_out_of_time(server: Server, job: str, files: list[dict]) -> None:
    """Let the uploads pass their own time while the session stays awake and the results of the job last."""
    due = max(session_of(server).files[file["file_id"]].expires_at for file in files)
    server.clock.skip(300)
    assert server.api.status(job)["state"] in ("done", "partial", "cancelled")
    server.clock.skip(due + 1 - server.clock.now)
    server.jobs.sweep()


def test_only_the_uploads_of_finished_mixes_stay_for_details(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, client, jobs = server.api, server.client, server.jobs
    first_job_ends_later_than_its_uploads(server, monkeypatch)
    mixes, refs = uploads(server)
    jobs.worker, jobs.analyzer = album.fail_second, album.scan
    status = api.settled(api.start(mixes, refs, "partial")["job_id"])
    assert [item["state"] for item in status["items"]] == ["done", "failed", "done"]
    # Only the finished mixes keep their upload for Details; the others are back to their own time
    assert pins_of(server, mixes) == [1, 0, 1]
    uploads_run_out_of_time(server, status["job_id"], [*mixes, *refs])
    # The failed mix and the reference are gone. The job and the uploads of its two finished mixes stay.
    assert on_disk(server, mixes) == [True, False, True] and on_disk(server, refs) == [False]
    assert pins_of(server, mixes) == [1, None, 1]
    # Kept for Details does not mean available for a new job.
    assert server.storage.available(session_of(server), [mix["file_id"] for mix in mixes]) == []
    for item in (status["items"][0], status["items"][2]):
        assert client.get(item["wav24"]).status_code == 200
    # With the results gone, so are the uploads that only Details needed
    server.clock.skip(60)
    jobs.sweep()
    assert on_disk(server, mixes) == [False, False, False]
    assert not (server.data / "jobs" / status["job_id"]).exists()


def test_the_uploads_of_a_cancelled_rest_are_not_kept_for_details(
    server: Server, album: ModuleType, idle: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, jobs = server.api, server.jobs
    first_job_ends_later_than_its_uploads(server, monkeypatch)
    mixes, refs = uploads(server)
    jobs.worker, jobs.analyzer = album.hold_second, album.scan
    job_id = api.start(mixes, refs)["job_id"]
    api.at_item(job_id, 1, "running", "matching_eq")
    # Another job waits on the same uploads and keeps its own hold on all of them
    jobs.worker = idle
    waiting = api.start(mixes, refs, "waiting")["job_id"]
    assert pins_of(server, mixes) == [2, 2, 2]
    api.cancel(job_id)
    status = api.settled(job_id)
    assert [item["state"] for item in status["items"]] == ["done", "cancelled", "cancelled"]
    # The first job holds only the upload of its finished mix now; the waiting job still holds all three
    assert pins_of(server, mixes) == [2, 1, 1]
    api.cancel(waiting)
    assert api.settled(waiting)["state"] == "cancelled"
    assert pins_of(server, mixes) == [1, 0, 0]
    # Past their own time, the uploads of the cancelled mixes and the reference go; the finished mix stays
    uploads_run_out_of_time(server, job_id, [*mixes, *refs])
    assert on_disk(server, mixes) == [True, False, False] and on_disk(server, refs) == [False]
    assert pins_of(server, mixes) == [1, None, None]
    assert api.status(job_id)["items"][0]["state"] == "done"
