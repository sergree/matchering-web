# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""What a failure inside Details may cost: the request, and never the mastering of its job."""

from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

from matchering_web.jobs import FAILED_DETAILS, NO_PROFILE
from matchering_web.storage import JobFolder, Output

from .helpers import OUTPUTS, Server, until
from .test_details_queue import mastered


def mastering_is_untouched(server: Server, before: dict, after: dict, files: dict[str, bytes]) -> None:
    """The state, the error, the links, and the files of a job are as they were before Details failed."""
    same = {key: value for key, value in after.items() if key != "items"}
    assert same == {key: value for key, value in before.items() if key != "items"}
    assert "error" not in after and "profile" not in after
    [item] = after["items"]
    assert all(server.client.get(item[kind]).content == files[kind] for kind in OUTPUTS)


def test_a_check_of_the_disk_that_fails_costs_only_the_profile(server: Server) -> None:
    api = server.api
    job_id, target, files = mastered(server)
    before = api.status(job_id)
    # The question for the free space of the disk fails once. That is neither a full disk nor a reason to stop.
    free = server.storage.free
    asked: list[str] = []

    def unavailable(path: str) -> int:
        asked.append(path)
        if len(asked) == 1:
            raise OSError("test: disk statistics are unavailable")
        return free(path)

    with patch.object(server.storage, "free", unavailable):
        code, _ = api.details(job_id, target)
        assert code == 202
        details = api.measured(job_id, 0)
    assert asked
    # The loudness was measured, the profile was left out, and the disk is not blamed
    assert details["state"] == "failed" and details["error"] == NO_PROFILE
    assert details["before"]["integrated_lufs"] is not None, details
    assert details["after"]["integrated_lufs"] is not None, details
    mastering_is_untouched(server, before, api.status(job_id), files)
    # The request is over: a repeat is answered with 200
    assert api.details(job_id, target)[0] == 200
    # The next request of the queue works as if nothing had happened, profile included
    later, other, _ = mastered(server, seed=3, key="later")
    api.details(later, other)
    assert api.measured(later, 0)["state"] == "done" and "profile" in api.status(later)


@pytest.mark.parametrize(("broken", "reason"), [(OSError, NO_PROFILE), (RuntimeError, FAILED_DETAILS)])
def test_an_error_of_the_server_inside_details_ends_the_request_and_not_the_job(
    server: Server, broken: type[BaseException], reason: str
) -> None:
    api = server.api
    job_id, target, files = mastered(server)
    before = api.status(job_id)
    publish = server.storage.publish

    def refusing(folder: JobFolder, outputs: dict[str, Output]) -> None:
        if "profile" in outputs:
            raise broken("test: disk statistics are unavailable in the text of the system")
        publish(folder, outputs)

    with patch.object(server.storage, "publish", refusing):
        api.details(job_id, target)
        details = api.measured(job_id, 0)
    # The measurements were kept, the link was not, and the reason is a short one of the server
    assert details["state"] == "failed" and details["error"] == reason, details
    assert "disk statistics" not in details["error"]
    assert details["before"]["integrated_lufs"] is not None, details
    assert details["after"]["integrated_lufs"] is not None, details
    mastering_is_untouched(server, before, api.status(job_id), files)
    assert api.details(job_id, target)[0] == 200
    # With the server in order again, another mix gets its profile
    later, other, _ = mastered(server, seed=3, key="later")
    api.details(later, other)
    assert api.measured(later, 0)["state"] == "done" and "profile" in api.status(later)


def test_the_code_and_the_body_of_an_answer_come_from_one_look_at_the_job(
    server: Server, measure: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, jobs = server.api, server.jobs
    job_id, target, _ = mastered(server)
    jobs.measurer = measure.finish
    ask, look = jobs.details, jobs.status

    def late(job: Any, target_id: str) -> Any:
        answer = ask(job, target_id)
        # The measurements end between the look at the job and the moment the answer leaves
        until(lambda: look(job)["items"][0]["details"]["state"] == "done")
        return answer

    monkeypatch.setattr(jobs, "details", late)
    # The first answer shows the request as it was queued, under 202: one look at the job for both
    code, shown = api.details(job_id, target)
    assert code == 202 and shown["items"][0]["details"] == {"state": "queued"}
    monkeypatch.undo()
    # The next look tells that the request is over
    code, again = api.details(job_id, target)
    assert code == 200 and again["items"][0]["details"]["state"] == "done"
