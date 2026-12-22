# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""How long uploads, results, and sessions stay, and what a cleanup may remove."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from matchering_web.app import API, COOKIE

from .helpers import KEYED, MARKER, Server, gone, stored, wav_bytes


def finished(server: Server, key: str = "key") -> SimpleNamespace:
    """Upload a pair, master it, and return the job with its item and both uploads."""
    api = server.api
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(5, seed=2))
    job_id = api.start(mix["file_id"], reference["file_id"], key)["job_id"]
    status = api.settled(job_id)
    assert status["state"] == "done"
    return SimpleNamespace(job_id=job_id, item=status["items"][0], mix=mix, reference=reference)


def expire(server: Server, done: Any) -> None:
    """Let the result run out of time while the client keeps asking, so its session stays awake."""
    server.clock.skip(300)
    assert server.api.status(done.job_id)["state"] == "done"
    server.clock.skip(301)
    assert server.client.get(f"{API}/jobs/{done.job_id}").status_code == 404


def test_results_expire_but_a_download_that_started_in_time_ends(server: Server) -> None:
    client = server.client
    done = finished(server)
    whole = client.get(done.item["wav16"]).content
    session = server.storage.session(client.cookies.get(COOKIE))
    job = server.jobs.lookup(session, done.job_id)
    assert job is not None
    handle, _ = server.storage.open_output(job.folder, done.item["wav16"].rsplit("/", 1)[-1])
    expire(server, done)
    # Expired IDs are refused at once, before anything has left the disk
    body = {"target_ids": [done.mix["file_id"]], "reference_ids": [done.reference["file_id"]]}
    assert client.post(f"{API}/jobs", headers=KEYED, json=body).status_code == 404
    server.jobs.sweep()
    assert handle.read() == whole
    handle.close()
    server.jobs.sweep()
    assert stored(server) == [] and len(server.jobs) == 0 and len(server.storage) == 1


def test_a_result_that_expires_between_the_lookup_and_the_open_is_a_404(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = finished(server)
    original = server.storage.open_output

    def late(folder: Any, output_id: str) -> Any:
        # The result runs out of time after the job was found and before its file is opened
        server.clock.skip(601)
        return original(folder, output_id)

    monkeypatch.setattr(server.storage, "open_output", late)
    assert server.client.get(done.item["wav16"]).status_code == 404


def test_the_key_is_free_once_its_job_has_expired_and_survives_the_cleanup(server: Server) -> None:
    api, clock = server.api, server.clock
    done = finished(server, "again")
    clock.skip(300)
    api.status(done.job_id)
    clock.skip(301)
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(5, seed=2))
    second = api.start(mix["file_id"], reference["file_id"], "again")["job_id"]
    assert second != done.job_id
    assert api.start(mix["file_id"], reference["file_id"], "again")["job_id"] == second
    # The cleanup forgets the old job and must keep the key of the newer one
    server.jobs.sweep()
    assert api.start(mix["file_id"], reference["file_id"], "again")["job_id"] == second


def test_a_key_whose_job_was_forgotten_starts_a_new_job(server: Server) -> None:
    api = server.api
    done = finished(server, "later")
    expire(server, done)
    # The old job is gone before anybody used its key again
    server.jobs.sweep()
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(5, seed=2))
    fresh = api.start(mix["file_id"], reference["file_id"], "later")
    assert fresh["job_id"] != done.job_id
    assert api.start(mix["file_id"], reference["file_id"], "later")["job_id"] == fresh["job_id"]


def test_a_refused_retry_of_expired_inputs_leaves_no_new_record(server: Server) -> None:
    api, client, clock = server.api, server.client, server.clock
    done = finished(server, "again")
    clock.skip(300)
    api.status(done.job_id)
    clock.skip(301)
    body = {"target_ids": [done.mix["file_id"]], "reference_ids": [done.reference["file_id"]]}
    headers = {**MARKER, "Idempotency-Key": "again"}
    assert client.post(f"{API}/jobs", headers=headers, json=body).status_code == 404
    assert len(server.jobs) == 1
    # The refused retry has dropped its key, so the cleanup of the old job has nothing to forget
    server.jobs.sweep()
    assert len(server.jobs) == 0
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(5, seed=2))
    fresh = api.start(mix["file_id"], reference["file_id"], "again")
    assert fresh["job_id"] != done.job_id


def test_an_idle_session_ends_and_takes_its_files_with_it(server: Server) -> None:
    api, client, clock = server.api, server.client, server.clock
    done = finished(server)
    assert len(server.storage) == 1
    clock.skip(601)
    assert client.get(f"{API}/jobs/{done.job_id}").json()["code"] == "session_required"
    server.jobs.sweep()
    assert stored(server) == [] and len(server.jobs) == 0 and len(server.storage) == 0
    # The next session starts clean and has never heard of the old job
    assert client.post(f"{API}/session", headers=MARKER).json() == {"created": True, "expires_in": 600}
    assert client.get(f"{API}/jobs/{done.job_id}").status_code == 404
    api.upload("a.wav", wav_bytes(4, seed=2))
    assert len(server.storage) == 1


def test_a_sleeping_client_comes_back_to_a_waiting_job(server: Server, idle: Callable[..., None]) -> None:
    api, client, clock = server.api, server.client, server.clock
    server.jobs.worker = idle
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    running = api.start(mix["file_id"], reference["file_id"], "running")["job_id"]
    api.at_stage(running, "loading")
    waiting = api.start(mix["file_id"], reference["file_id"], "waiting")["job_id"]
    clock.skip(601)
    server.jobs.sweep()
    # The tab slept for longer than the idle time, but its jobs still need it
    assert client.post(f"{API}/session", headers=MARKER).json() == {"created": False, "expires_in": 600}
    assert api.status(waiting)["state"] == "queued"
    assert api.status(running)["state"] == "running"


def test_the_session_lasts_as_long_as_the_retrieval_period(server: Server) -> None:
    api, client, clock = server.api, server.client, server.clock
    done = finished(server)
    clock.skip(599)
    server.jobs.sweep()
    # Nobody asked for the result for 599 seconds, it still belongs to its session
    assert api.status(done.job_id)["state"] == "done"
    # With nothing left to fetch, the usual idle time applies from the last request
    clock.skip(601)
    assert client.get(f"{API}/jobs/{done.job_id}").json()["code"] == "session_required"
    server.jobs.sweep()
    assert stored(server) == [] and len(server.storage) == 0


def test_inputs_of_a_running_job_outlive_their_own_deadline(server: Server, idle: Callable[..., None]) -> None:
    api, clock = server.api, server.clock
    server.jobs.worker = idle
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    job_id = api.start(mix["file_id"], reference["file_id"])["job_id"]
    api.at_stage(job_id, "loading")
    for seconds in (300, 350):
        clock.skip(seconds)
        assert api.status(job_id)["state"] == "running"
    server.jobs.sweep()
    assert set(stored(server)) == {f"files/{mix['file_id']}", f"files/{reference['file_id']}", f"jobs/{job_id}"}
    api.cancel(job_id)
    assert api.settled(job_id)["state"] == "cancelled"


def test_cleanup_runs_between_jobs(server: Server, idle: Callable[..., None]) -> None:
    api, clock = server.api, server.clock
    server.jobs.worker = idle
    mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
    spare = api.upload("spare.wav", wav_bytes(4, seed=3))
    running = api.start(mix["file_id"], reference["file_id"], "running")["job_id"]
    api.at_stage(running, "loading")
    waiting = api.start(mix["file_id"], reference["file_id"], "waiting")["job_id"]
    clock.skip(601)
    assert (server.data / "files" / spare["file_id"]).exists()
    api.cancel(running)
    assert api.settled(running)["state"] == "cancelled"
    # The queue is never empty, the expired upload still goes between the two jobs
    assert gone(server, f"files/{spare['file_id']}")
    assert api.at_stage(waiting, "loading")["state"] == "running"
    api.cancel(waiting)
    assert api.settled(waiting)["state"] == "cancelled"


def test_sweeps_leave_alone_what_the_server_did_not_store(server: Server) -> None:
    # Leftovers of another application, also inside the folders of this one
    strangers = [
        server.data / "db.sqlite3",
        server.data / "media" / "old.wav",
        server.data / "files" / "lost.wav",
        server.data / "jobs" / "old" / "result.wav",
    ]
    for path in strangers:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not ours")
    own = server.api.upload("mix.wav", wav_bytes(4, seed=1))
    server.clock.skip(601)
    server.jobs.sweep()
    assert not (server.data / "files" / own["file_id"]).exists()
    assert [path.read_bytes() for path in strangers] == [b"not ours"] * len(strangers)
