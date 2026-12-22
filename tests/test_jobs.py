# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The queue: repeated requests, cancellation, a dying worker, and library errors."""

import multiprocessing
import os
import signal
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import matchering as mg
import pytest
from fastapi.testclient import TestClient

from matchering_web.app import API, COOKIE
from matchering_web.jobs import INTERRUPTED, Job, JobManager, Stage, _master

from .helpers import BASE, MARKER, Api, Server, gone, nan_bytes, starts, wav_bytes, worker_of

if TYPE_CHECKING:
    from multiprocessing.process import BaseProcess

    from matchering_web.storage import Storage


def library_message(code: int) -> str:
    return str(mg.ModuleError(mg.Code(code))).split(": ", 1)[1]


def first_output_link(server: Server, job_id: str) -> str:
    """The link to a real output of the job, although the API has not given it out yet."""
    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    job = server.jobs.lookup(session, job_id)
    assert job is not None
    return f"{API}/jobs/{job_id}/files/{next(iter(job.folder.outputs))}"


def test_the_same_key_returns_the_same_job_and_other_files_conflict(server: Server) -> None:
    api = server.api
    target, reference, other = (
        api.upload("mix.wav", wav_bytes(4, seed=1)),
        api.upload("reference.wav", wav_bytes(5, seed=2)),
        api.upload("another.wav", wav_bytes(4, seed=3)),
    )
    body = {"target_ids": [target["file_id"]], "reference_ids": [reference["file_id"]]}
    headers = {**MARKER, "Idempotency-Key": "double-click"}
    first = server.client.post(f"{API}/jobs", headers=headers, json=body)
    again = server.client.post(f"{API}/jobs", headers=headers, json=body)
    assert (first.status_code, again.status_code) == (202, 202)
    assert first.json()["job_id"] == again.json()["job_id"]
    swapped = {"target_ids": [other["file_id"]], "reference_ids": [reference["file_id"]]}
    conflict = server.client.post(f"{API}/jobs", headers=headers, json=swapped)
    assert (conflict.status_code, conflict.json()) == (
        409,
        {"code": "idempotency_conflict", "message": "This key was already used for other files"},
    )
    assert len(server.jobs) == 1
    # Another session owns its own keys
    stranger = Api(TestClient(server.app, base_url=BASE))
    own = stranger.upload("mix.wav", wav_bytes(4, seed=3)), stranger.upload("reference.wav", wav_bytes(4, seed=4))
    second = stranger.start(own[0]["file_id"], own[1]["file_id"], "double-click")
    assert second["job_id"] != first.json()["job_id"] and len(server.jobs) == 2


def test_the_same_key_sent_at_once_still_makes_one_job(server: Server) -> None:
    api = server.api
    target, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    jobs = server.jobs
    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    both = Barrier(2)

    def submit(_: int) -> Job | None:
        both.wait(timeout=10)
        return jobs.submit(session, target["file_id"], reference["file_id"], "double-click")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(submit, range(2)))
    assert first is not None and first is second and len(jobs) == 1
    jobs.cancel(first)


def test_cancel_before_and_during_work_and_the_next_pair_still_works(server: Server, idle: Callable[..., None]) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker = idle
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    running = api.start(mix["file_id"], reference["file_id"], "running")["job_id"]
    status = api.at_stage(running, "loading")
    assert status["state"] == "running"
    assert status["items"][0] == {"target_id": mix["file_id"], "state": "running", "stage": "loading"}
    # The outputs are already being written, yet nothing is downloadable before the job is done
    assert server.client.get(first_output_link(server, running)).status_code == 404
    # One queue for everything: the next job waits
    queued = api.start(mix["file_id"], reference["file_id"], "queued")["job_id"]
    assert api.status(queued)["state"] == "queued"
    assert api.cancel(queued)["state"] == "cancelled"
    assert api.cancel(running)["state"] in ("cancelling", "cancelled")
    for job_id in (running, queued):
        status = api.settled(job_id)
        assert status["state"] == "cancelled" and status["expires_at"] is not None
        assert status["items"] == [{"target_id": mix["file_id"], "state": "cancelled"}]
        assert api.cancel(job_id)["state"] == "cancelled"
    assert starts(server) == [str(server.data / "files" / mix["file_id"])]
    assert gone(server, f"jobs/{running}")
    assert not list(server.data.joinpath("jobs").iterdir())
    # Two jobs held the same inputs: each pin is released exactly once
    session = server.storage.session(server.client.cookies.get(COOKIE))
    held = [server.storage.file(session, file["file_id"]) for file in (mix, reference)]
    assert [file.pins if file else None for file in held] == [0, 0]
    # The real worker goes on where the slow one stopped
    jobs.worker = _master
    after = api.settled(api.start(mix["file_id"], reference["file_id"], "after")["job_id"])
    assert (after["state"], after["items"][0]["state"]) == ("done", "done")


def test_a_killed_worker_fails_its_job_and_the_queue_goes_on(server: Server, idle: Callable[..., None]) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker = idle
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    job_id = api.start(mix["file_id"], reference["file_id"])["job_id"]
    api.at_stage(job_id, "loading")
    worker = jobs.process
    assert worker is not None and worker.is_alive() and worker.pid is not None
    os.kill(worker.pid, signal.SIGTERM)
    status = api.settled(job_id)
    assert status["state"] == "failed" and status["expires_at"] is not None
    assert status["items"][0] == {"target_id": mix["file_id"], "state": "failed", "error": {"message": INTERRUPTED}}
    assert not worker.is_alive() and jobs.process is None
    assert gone(server, f"jobs/{job_id}")
    assert not list(server.data.joinpath("jobs").iterdir())
    jobs.worker = _master
    short = api.upload("short.wav", wav_bytes(4, seed=3))
    assert api.settled(api.start(short["file_id"], reference["file_id"], "next")["job_id"])["state"] == "done"


def test_the_mix_as_its_own_reference_fails_with_the_library_code(server: Server) -> None:
    api = server.api
    mix = wav_bytes(4, seed=1)
    # Same bytes, another name: only the library can tell
    target, copy = api.upload("mix.wav", mix), api.upload("copy.wav", mix)
    job_id = api.start(target["file_id"], copy["file_id"])["job_id"]
    worker = worker_of(server)
    status = api.settled(job_id)
    # The status request itself is fine, the job is what failed
    assert status["state"] == "failed" and status["expires_at"] is not None
    assert status["items"][0] == {
        "target_id": target["file_id"],
        "state": "failed",
        "error": {"code": 4005, "message": library_message(4005)},
    }
    # A handled library error ends in an ordinary exit, not in a killed process
    assert worker.exitcode == 0
    # Nothing is downloadable from a failed job, not even by a real output ID
    assert server.client.get(first_output_link(server, job_id)).status_code == 404


def test_messages_that_the_worker_left_in_the_pipe_are_read() -> None:
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    gone, writer = context.Pipe(duplex=False)
    writer.close()
    sender.send(("stage", "2003: Loading and analysis"))
    sender.send(("error", str(mg.ModuleError(mg.Code.ERROR_TARGET_EQUALS_REFERENCE))))
    sender.close()
    nothing: Any = cast("Any", None)
    job = Job("id", nothing, "key", nothing, nothing)
    exited = cast("BaseProcess", SimpleNamespace(sentinel=gone))
    JobManager(cast("Storage", None), "/api/v1/jobs")._listen(job, receiver, exited)
    assert (job.stage, job.reported, job.code) == (Stage.LOADING, "error", 4005)


def test_stopping_the_queue_leaves_no_worker_and_starts_nothing_else(server: Server, idle: Callable[..., None]) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker = idle
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    running = api.start(mix["file_id"], reference["file_id"], "running")["job_id"]
    api.at_stage(running, "loading")
    worker = jobs.process
    queued = api.start(mix["file_id"], reference["file_id"], "queued")["job_id"]
    jobs.stop()
    assert worker is not None and not worker.is_alive() and jobs.process is None
    assert not [thread.name for thread in threading.enumerate() if thread.name == "matchering-web-jobs"]
    assert api.status(running)["state"] == "cancelled"
    assert api.status(queued)["state"] == "cancelled"
    assert starts(server) == [str(server.data / "files" / mix["file_id"])]
    assert not list(server.data.joinpath("jobs").iterdir())


def test_a_damaged_wav_passes_the_upload_and_fails_with_the_library_code(server: Server) -> None:
    api = server.api
    # A valid header with NaN samples: only decoding the whole track shows it
    damaged, reference = api.upload("damaged.wav", nan_bytes()), api.upload("reference.wav", wav_bytes(4, seed=2))
    status = api.settled(api.start(damaged["file_id"], reference["file_id"])["job_id"])
    assert (status["state"], status["items"][0]) == (
        "failed",
        {"target_id": damaged["file_id"], "state": "failed", "error": {"code": 4001, "message": library_message(4001)}},
    )
    assert gone(server, f"jobs/{status['job_id']}")
    assert not list(server.data.joinpath("jobs").iterdir())


@pytest.mark.parametrize(
    ("worker", "exitcode"), [("done_then_die", 3), ("error_then_die", 1), ("done_without_files", 0)]
)
def test_a_worker_whose_report_does_not_match_what_it_left_is_not_a_clean_exit(
    server: Server, liar: ModuleType, worker: str, exitcode: int
) -> None:
    # The exit code and the files on disk must agree with the last message, whatever it says
    server.jobs.worker = getattr(liar, worker)
    api = server.api
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    job_id = api.start(mix["file_id"], reference["file_id"])["job_id"]
    process = worker_of(server)
    status = api.settled(job_id)
    assert process.exitcode == exitcode
    assert status["state"] == "failed"
    assert status["items"][0] == {"target_id": mix["file_id"], "state": "failed", "error": {"message": INTERRUPTED}}
    assert gone(server, f"jobs/{job_id}")
    assert not list(server.data.joinpath("jobs").iterdir())


def test_stopping_the_queue_ends_waiting_jobs_without_starting_a_process(
    server: Server, idle: Callable[..., None]
) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker = idle
    # No worker thread: the queue only collects, as it does for a job behind a long one
    jobs.stop()
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    waiting = api.start(mix["file_id"], reference["file_id"])["job_id"]
    assert api.status(waiting)["state"] == "queued"
    jobs.stop()
    status = api.status(waiting)
    assert status["state"] == "cancelled" and status["expires_at"] is not None
    assert starts(server) == []
    assert not list(server.data.joinpath("jobs").iterdir())
