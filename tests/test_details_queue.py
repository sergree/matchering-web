# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Details in the queue: who may ask, what a request waits for, what survives a failure, and what time does."""

import threading
from collections.abc import Callable
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from matchering_web.jobs import (
    INTERRUPTED_DETAILS,
    NO_AFTER,
    NO_BEFORE,
    NO_GRAPH,
    NO_PROFILE,
    NO_PROFILE_ROOM,
)
from matchering_web.storage import Session
from matchering_web.worker import measure as real_measure

from .helpers import (
    API,
    BASE,
    COOKIE,
    MARKER,
    OUTPUTS,
    PLENTY,
    Server,
    gone,
    measuring,
    processes_of,
    profile_bytes,
    stored,
    until,
    wav_bytes,
)

MIX_NOT_READY = "Details are available only for completed mixes."
UNKNOWN_MIX = "This mix is not part of the job"
UNKNOWN_JOB = {"code": "unknown_job", "message": "Unknown job"}
BEFORE = {"integrated_lufs": -18.4, "true_peak_db": -4.7}
AFTER = {"integrated_lufs": -12.9, "true_peak_db": -0.3}


def stereo(seed: int, seconds: float = 4) -> bytes:
    return wav_bytes(seconds, seed=seed, channels=2)


def mastered(server: Server, seed: int = 1, key: str = "key") -> tuple[str, str, dict[str, bytes]]:
    """Master one pair with the real library: return the job, its mix, and the files the links give."""
    api = server.api
    target, ref = api.upload("mix.wav", stereo(seed)), api.upload("reference.wav", stereo(seed + 1))
    job_id = api.start(target, ref, key)["job_id"]
    status = api.settled(job_id)
    [item] = status["items"]
    assert status["state"] == "done"
    return job_id, target["file_id"], {kind: api.client.get(item[kind]).content for kind in OUTPUTS}


def session_of(server: Server) -> Session:
    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    return session


def test_two_requests_for_one_mix_share_one_process_and_one_result(server: Server, measure: ModuleType) -> None:
    api, jobs = server.api, server.jobs
    job_id, target, _ = mastered(server)
    jobs.measurer = measure.hold
    with processes_of(server) as started:
        code, first = api.details(job_id, target)
        assert code == 202 and first["items"][0]["details"] == {"state": "queued"}
        until(lambda: measuring(server) == [str(server.data / "files" / target)])
        # A second tab asks while the first request is on its way
        code, second = api.details(job_id, target)
        assert code == 202 and second["items"][0]["details"] == {"state": "running"}
    assert len(started) == 1
    # The process is stopped: the one request fails once, and both tabs see the same
    started[0].terminate()
    started[0].join(10)
    one = api.measured(job_id, 0)
    code, two = api.details(job_id, target)
    assert one["state"] == "failed" and code == 200
    assert two["items"][0]["details"] == one
    assert measuring(server) == [str(server.data / "files" / target)]


def test_details_wait_for_the_rest_of_the_album_and_are_not_cancelled_with_it(
    server: Server, album: ModuleType
) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker, jobs.analyzer = album.wait_last, album.scan
    mixes = [api.upload(f"mix-{number}.wav", stereo(number, 2)) for number in (1, 2, 3)]
    refs = [api.upload("reference.wav", stereo(9, 2))]
    job_id = api.start(mixes, refs)["job_id"]
    held = api.at_item(job_id, 2, "running", "loading")
    assert held["state"] == "running" and "expires_at" not in held
    with processes_of(server) as started:
        code, waiting = api.details(job_id, mixes[0]["file_id"])
        assert code == 202 and waiting["items"][0]["details"] == {"state": "queued"}
        # Nothing is measured while another mix of the same job is still being mastered
        assert api.status(job_id)["items"][0]["details"] == {"state": "queued"}
    assert started == []
    # The rest of the album is cancelled: the request for the finished mix is not
    api.cancel(job_id)
    cancelled = api.settled(job_id)
    assert cancelled["state"] == "cancelled"
    assert [item["state"] for item in cancelled["items"]] == ["done", "done", "cancelled"]
    details = api.measured(job_id, 0)
    after = api.status(job_id)
    # The stand-in wrote no graph: that is told, and the loudness was measured all the same
    assert details["state"] == "failed" and details["error"] == NO_GRAPH
    assert set(details) == {"state", "before", "after", "error"}
    # The job is as the cancel left it
    assert {key: value for key, value in after.items() if key != "items"} == {
        key: value for key, value in cancelled.items() if key != "items"
    }


def test_only_ones_own_finished_mix_has_details(
    server: Server, album: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, client, clock = server.api, server.client, server.clock
    server.jobs.worker, server.jobs.analyzer = album.fail_second, album.scan
    mixes = [api.upload(f"mix-{number}.wav", stereo(number, 2)) for number in (1, 2)]
    refs = [api.upload("reference.wav", stereo(9, 2))]
    status = api.settled(api.start(mixes, refs)["job_id"])
    assert status["state"] == "partial"
    done, failed = (mix["file_id"] for mix in mixes)
    path = f"{API}/jobs/{status['job_id']}/items"
    # The gate comes before anything else: every POST needs the marker
    assert client.post(f"{path}/{done}/details").status_code == 403
    # A mix without a master, and a mix that is not part of the job
    for target, code, name, message in (
        (failed, 409, "mix_not_ready", MIX_NOT_READY),
        ("missing", 404, "unknown_mix", UNKNOWN_MIX),
    ):
        response = client.post(f"{path}/{target}/details", headers=MARKER)
        assert (response.status_code, response.json()) == (code, {"code": name, "message": message}), target
    assert all("details" not in item for item in api.status(status["job_id"])["items"])
    # Another session gets one answer for the job, be the mix real or not
    stranger = TestClient(server.app, base_url=BASE)
    stranger.post(f"{API}/session", headers=MARKER)
    for target in (done, "missing"):
        response = stranger.post(f"{path}/{target}/details", headers=MARKER)
        assert (response.status_code, response.json()) == (404, UNKNOWN_JOB), target
    # The job runs out of time between the lookup of the route and the queueing: nothing is queued for it
    ready = server.storage.ready
    asked: list[object] = []

    def expiring(folder: Session) -> bool:
        asked.append(folder)
        return ready(folder) if len(asked) != 2 else False

    with monkeypatch.context() as patch:
        patch.setattr(server.storage, "ready", expiring)
        response = client.post(f"{path}/{done}/details", headers=MARKER)
    assert (response.status_code, response.json()) == (404, UNKNOWN_JOB)
    assert all("details" not in item for item in api.status(status["job_id"])["items"])
    # A job that ran out of time is as good as unknown. The session stays awake: it keeps asking.
    clock.skip(300)
    assert api.status(status["job_id"])["state"] == "partial"
    clock.skip(301)
    response = client.post(f"{path}/{done}/details", headers=MARKER)
    assert (response.status_code, response.json()) == (404, UNKNOWN_JOB)


def test_inputs_stay_for_details_until_the_results_expire(
    server: Server, album: ModuleType, idle: Callable[..., None]
) -> None:
    api, jobs, clock = server.api, server.jobs, server.clock
    jobs.worker, jobs.analyzer = album.wait_first, album.scan
    target, ref = api.upload("mix.wav", stereo(1)), api.upload("reference.wav", stereo(2))
    kept = api.start(target, ref)["job_id"]
    api.at_stage(kept, "loading")
    # A second job waits behind the first one, on the same two files
    jobs.worker = idle
    other = api.start(target, ref, "other")["job_id"]
    session = session_of(server)
    mix, reference = session.files[target["file_id"]], session.files[ref["file_id"]]
    assert (mix.pins, reference.pins) == (2, 2)
    # The first job takes five minutes and the second one is cancelled: it keeps nothing
    clock.skip(300)
    (server.data / "release").touch()
    finished = api.settled(kept)
    api.cancel(other)
    assert api.settled(other)["state"] == "cancelled"
    # The state is published a moment before the folder of the job leaves the disk
    assert gone(server, f"jobs/{other}")
    assert (mix.pins, reference.pins) == (1, 1)
    # The inputs run out of time by their own clock while the results are still there to be measured
    clock.skip(301)
    jobs.sweep()
    assert set(stored(server)) == {f"files/{target['file_id']}", f"files/{ref['file_id']}", f"jobs/{kept}"}
    api.details(kept, target["file_id"])
    details = api.measured(kept, 0)
    assert details["before"]["integrated_lufs"] is not None
    # Measuring did not move the expiry of the job
    assert api.status(kept)["expires_at"] == finished["expires_at"]
    # With the results gone, so are the inputs that only Details needed
    clock.skip(300)
    assert api.client.get(f"{API}/jobs/{kept}").status_code == 404
    jobs.sweep()
    assert stored(server) == [] and (mix.pins, reference.pins) == (0, 0)


def test_a_request_that_waits_past_the_expiry_is_never_started(
    server: Server, measure: ModuleType, idle: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, jobs, clock = server.api, server.jobs, server.clock
    job_id, target, _ = mastered(server)
    # Another job holds the queue, and with it the one process
    jobs.worker = idle
    busy = api.start(api.upload("later.wav", stereo(5)), api.upload("reference-2.wav", stereo(6)), "busy")["job_id"]
    api.at_stage(busy, "loading")
    jobs.measurer = measure.hold
    # The queue thread says when it has dealt with the waiting request
    handled = threading.Event()
    measure_request = jobs._measure

    def watched(request: object) -> None:
        measure_request(request)
        handled.set()

    monkeypatch.setattr(jobs, "_measure", watched)
    with processes_of(server) as started:
        code, waiting = api.details(job_id, target)
        assert code == 202 and waiting["items"][0]["details"] == {"state": "queued"}
        # The job runs out of time while its request waits: its links close, while the session stays awake
        clock.skip(300)
        assert api.status(busy)["state"] == "running"
        clock.skip(301)
        assert api.client.get(f"{API}/jobs/{job_id}").status_code == 404
        api.cancel(busy)
        assert api.settled(busy)["state"] == "cancelled"
        # The queue moves on, and the expired request is dropped without a process
        until(handled.is_set)
    assert started == [] and measuring(server) == []
    jobs.sweep()
    assert stored(server) == []


def test_an_expiry_while_the_mix_is_being_read_closes_the_links_and_frees_the_files(
    server: Server, measure: ModuleType
) -> None:
    api, client, jobs, clock = server.api, server.client, server.jobs, server.clock
    job_id, target, _ = mastered(server)
    status = api.status(job_id)
    jobs.measurer = measure.hold
    with processes_of(server) as started:
        api.details(job_id, target)
        until(lambda: measuring(server) == [str(server.data / "files" / target)])
        # The job runs out of time under the request, while the session stays awake: nothing can be fetched
        clock.skip(300)
        assert client.get(f"{API}/jobs/{job_id}").status_code == 200
        clock.skip(301)
        assert client.get(f"{API}/jobs/{job_id}").status_code == 404
        assert client.get(status["items"][0]["wav16"]).status_code == 404
        # The cleanup comes while the process still runs, and takes what nobody can fetch
        jobs.sweep()
        assert gone(server, f"jobs/{job_id}")
        # The process ends: the request leaves nothing behind, and nothing stays on the disk
        started[0].terminate()
        started[0].join(10)
        until(lambda: jobs.process is None)
    jobs.sweep()
    assert stored(server) == [] and not started[0].is_alive()


@pytest.mark.parametrize("stand_in", ["die", "crash"])
def test_a_measuring_process_that_ends_without_a_result_fails_only_its_request(
    server: Server, measure: ModuleType, stand_in: str
) -> None:
    api, jobs = server.api, server.jobs
    job_id, target, files = mastered(server)
    jobs.measurer = getattr(measure, stand_in)
    api.details(job_id, target)
    details = api.measured(job_id, 0)
    # The request is over for good with one sentence, and the masters are as they were
    assert details == {"state": "failed", "error": INTERRUPTED_DETAILS}
    status = api.status(job_id)
    assert status["state"] == "done" and "profile" not in status
    assert all(api.client.get(status["items"][0][kind]).content == files[kind] for kind in OUTPUTS)
    code, again = api.details(job_id, target)
    assert code == 200 and again == status


def test_a_finished_profile_is_downloadable_during_measurement_and_survives_interruption(
    server: Server, measure: ModuleType
) -> None:
    api, jobs = server.api, server.jobs
    job_id, target, _ = mastered(server)
    expiry = api.status(job_id)["expires_at"]
    jobs.measurer = measure.hold_after_profile
    with processes_of(server) as started:
        api.details(job_id, target)
        until(lambda: "profile" in api.status(job_id))
        running = api.status(job_id)
        assert running["items"][0]["details"] == {"state": "running"}
        assert api.client.get(running["profile"]).content == profile_bytes()
    started[0].terminate()
    started[0].join(10)
    assert api.measured(job_id, 0) == {"state": "failed", "error": INTERRUPTED_DETAILS}
    final = api.status(job_id)
    assert final["profile"] == running["profile"] and final["expires_at"] == expiry
    assert api.client.get(final["profile"]).content == profile_bytes()


def test_a_partial_failure_keeps_what_worked(server: Server, measure: ModuleType) -> None:
    api, client, jobs = server.api, server.client, server.jobs
    # The profile cannot be saved: the loudness is measured all the same
    job_id, target, _ = mastered(server)
    jobs.measurer = measure.no_profile
    api.details(job_id, target)
    assert api.measured(job_id, 0) == {"state": "failed", "before": BEFORE, "after": AFTER, "error": NO_PROFILE}
    assert "profile" not in api.status(job_id)
    # Neither half of the loudness can be measured: the profile is made all the same
    job_id, target, _ = mastered(server, seed=3, key="second")
    jobs.measurer = measure.no_loudness
    api.details(job_id, target)
    assert api.measured(job_id, 0) == {"state": "failed", "error": f"{NO_BEFORE} {NO_AFTER}"}
    status = api.status(job_id)
    assert client.get(status["profile"]).content == profile_bytes()
    # One half is lost and the other kept: each half stands on its own, and the lost one is named
    for stand_in, kept, lost in (
        ("no_before", {"after": AFTER}, NO_BEFORE),
        ("no_after", {"before": BEFORE}, NO_AFTER),
    ):
        job_id, target, _ = mastered(server, seed=len(stand_in), key=stand_in)
        jobs.measurer = getattr(measure, stand_in)
        api.details(job_id, target)
        assert api.measured(job_id, 0) == {"state": "failed", **kept, "error": lost}, stand_in
    # Without room for the profile, nothing is written for it: the real library measures the loudness all the same
    job_id, target, files = mastered(server, seed=5, key="third")
    jobs.measurer = real_measure
    server.space.free = server.reserve
    api.details(job_id, target)
    details = api.measured(job_id, 0)
    server.space.free = PLENTY
    assert details["state"] == "failed" and details["error"] == NO_PROFILE_ROOM
    assert details["before"] != BEFORE and details["after"] != AFTER
    assert "profile" not in api.status(job_id)
    assert all(client.get(api.status(job_id)["items"][0][kind]).content == files[kind] for kind in OUTPUTS)
    # A measurer that says the profile is there and leaves none: the link waits for a whole file
    job_id, target, _ = mastered(server, seed=7, key="fourth")
    jobs.measurer = measure.false_profile
    api.details(job_id, target)
    assert api.measured(job_id, 0) == {"state": "failed", "before": BEFORE, "after": AFTER, "error": NO_PROFILE}
    assert "profile" not in api.status(job_id)


def test_the_next_job_hears_nothing_of_the_details_of_the_one_before(server: Server) -> None:
    api, client = server.api, server.client
    first, target, _ = mastered(server)
    api.details(first, target)
    api.measured(first, 0)
    before = api.status(first)
    second, other, _ = mastered(server, seed=3, key="second")
    status = api.status(second)
    [item] = status["items"]
    # No Details and no profile of the first job, and no link of it leads anywhere under the second
    assert set(item) == {"target_id", "state", *OUTPUTS, "report"} and "profile" not in status
    foreign = before["profile"].rsplit("/", 1)[-1]
    assert client.get(f"{API}/jobs/{second}/files/{foreign}").status_code == 404
    # What the second job measures is its own mix
    api.details(second, other)
    assert api.measured(second, 0)["before"] != before["items"][0]["details"]["before"]


def test_stopping_the_server_ends_the_measuring_process_and_starts_no_waiting_request(
    server: Server, measure: ModuleType
) -> None:
    api, jobs = server.api, server.jobs
    first, target, _ = mastered(server)
    second, other, _ = mastered(server, seed=3, key="second")
    jobs.measurer = measure.hold
    api.details(first, target)
    until(lambda: measuring(server))
    # A second request waits behind the first
    api.details(second, other)
    worker = jobs.process
    jobs.stop()
    assert worker is not None and not worker.is_alive() and jobs.process is None
    assert len(measuring(server)) == 1
