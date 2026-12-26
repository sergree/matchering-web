# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Details of a finished mix with the real library: nothing happens unasked, and what is asked for is measured."""

import io
from pathlib import Path
from typing import Any

import matchering as mg
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from matchering.report import measure

from .helpers import (
    API,
    BASE,
    OUTPUTS,
    Api,
    Server,
    assert_download,
    processes_of,
    profile_bytes_of,
    wav_bytes,
)


def stereo(seed: int, seconds: float, channels: int = 2) -> bytes:
    return wav_bytes(seconds, seed=seed, channels=channels)


def loudness_of(data: bytes) -> dict[str, float | None]:
    """An independent reading of one WAV file."""
    audio, rate = sf.read(io.BytesIO(data), always_2d=True)
    return measure(audio, rate).to_dict()


def prepared(mix: bytes, folder: Path) -> dict[str, float | None]:
    """The mix the way the library prepares it for mastering, loaded and checked on its own."""
    folder.mkdir()
    (folder / "mix.wav").write_bytes(mix)
    config = mg.Config(temp_folder=str(folder))
    audio, rate = mg.load(folder / "mix.wav", "target", str(folder))
    audio, rate = mg.check(audio, rate, config, "target")
    return measure(audio, rate).to_dict()


def direct_report(folder: Path, mix: bytes, reference: bytes) -> dict[str, Any]:
    """The whole report of one plain call that measures loudness, the way the library gives it."""
    folder.mkdir()
    (folder / "mix.wav").write_bytes(mix)
    (folder / "reference.wav").write_bytes(reference)
    report = mg.process(
        folder / "mix.wav",
        folder / "reference.wav",
        [mg.pcm16(folder / "wav16.wav"), mg.pcm24(folder / "wav24.wav")],
        preview_target=mg.pcm16(folder / "preview_target.wav"),
        preview_result=mg.pcm16(folder / "preview_result.wav"),
        measure_loudness=True,
    )
    return report.to_dict()


def test_nothing_is_measured_or_analyzed_while_details_are_closed(server: Server) -> None:
    api, client = server.api, server.client
    target, ref = api.upload("mix.wav", stereo(1, 4)), api.upload("reference.wav", stereo(2, 4))
    with processes_of(server) as started:
        pair = api.settled(api.start(target, ref)["job_id"])
    [item] = pair["items"]
    # One mix with one reference goes straight to the library: one process, no analysis, and no measurement
    assert [process.exitcode for process in started] == [0]
    assert set(item) == {"target_id", "state", *OUTPUTS, "report"} and "profile" not in pair
    assert not (server.data / "jobs" / pair["job_id"] / "profile.mgprofile").exists()
    # The graph comes from the usual call, which measures no loudness
    graph = client.get(item["report"]).json()
    assert set(graph) == {"eq", "limiter"} and set(graph["limiter"]) == {"reduction_db"}
    # An album analyzes its references once and masters every mix in a process of its own, and does nothing more
    mixes = [api.upload(f"mix-{number}.wav", stereo(number, 2)) for number in (3, 4)]
    refs = [api.upload("reference-2.wav", stereo(5, 3))]
    with processes_of(server) as started:
        album = api.settled(api.start(mixes, refs, "album")["job_id"])
    assert [process.exitcode for process in started] == [0, 0, 0]
    assert all(set(entry) == {"target_id", "state", *OUTPUTS, "report"} for entry in album["items"])
    # Asking for the status changes nothing either
    for _ in range(3):
        assert api.status(album["job_id"]) == album
    assert server.jobs.process is None


def test_details_of_a_pair_measure_the_mix_and_the_master_and_make_the_profile(server: Server, tmp_path: Path) -> None:
    api, client = server.api, server.client
    mix, reference = stereo(1, 4), stereo(2, 4)
    target, ref = api.upload("mix.wav", mix), api.upload("Orbit.Live.wav", reference)
    job_id = api.start(target, ref)["job_id"]
    before = api.settled(job_id)
    [item] = before["items"]
    files = {kind: client.get(item[kind]).content for kind in OUTPUTS}
    # The request answers at once and leaves every link as it was
    with processes_of(server) as started:
        code, waiting = api.details(job_id, target["file_id"])
        assert code == 202 and waiting["items"][0]["details"] == {"state": "queued"}
        details = api.measured(job_id, 0)
    # One process measured the mix and made the profile, and nothing was mastered again
    assert [process.exitcode for process in started] == [0]
    library = direct_report(tmp_path / "direct", mix, reference)
    assert details == {
        "state": "done",
        # The prepared mix, with the very numbers that the library itself reports for it
        "before": library["target"],
        # The WAV with 24 bits, measured after its export
        "after": loudness_of(files["wav24"]),
    }
    exported = library["results"][1]["loudness"]["integrated_lufs"]
    assert details["after"]["integrated_lufs"] == pytest.approx(exported, abs=0.01)
    after = api.status(job_id)
    assert after["items"][0]["details"] == details
    # The job is as it was, but for the Details and the profile: its state, its links, and its expiry
    assert {key: value for key, value in after.items() if key != "profile"} == {
        **before,
        "items": [{**item, "details": details}],
    }
    assert after["profile"].startswith(f"{API}/jobs/{job_id}/files/")
    assert all(client.get(item[kind]).content == files[kind] for kind in OUTPUTS)
    # The profile is the one that the library makes of the reference. A new session masters the same mix with it.
    profile = client.get(after["profile"])
    assert_download(profile, profile.content, "profile", "application/json")
    assert profile.headers["content-disposition"].endswith("filename*=utf-8''Orbit.Live.mgprofile")
    assert profile.content == profile_bytes_of([reference])
    stranger = Api(TestClient(server.app, base_url=BASE))
    given, fresh = stranger.upload("given.mgprofile", profile.content), stranger.upload("mix.wav", mix)
    again = stranger.settled(stranger.start(fresh, profile=given)["job_id"])
    assert again["state"] == "done"
    for kind in OUTPUTS:
        assert stranger.client.get(again["items"][0][kind]).content == files[kind]
    # A second tab gets the same request with its result, and nothing starts again
    with processes_of(server) as started_again:
        code, repeated = api.details(job_id, target["file_id"])
        assert code == 200 and repeated == after
    assert started_again == []


def test_details_of_album_mixes_need_no_reference_and_run_once_per_mix(server: Server, tmp_path: Path) -> None:
    api, client = server.api, server.client
    references = [stereo(9, 4), stereo(8, 3)]
    # The second mix is at another rate: the library prepares it before it measures anything
    mixes = [stereo(1, 4), wav_bytes(3, seed=2, channels=2, rate=48000), stereo(3, 2)]
    targets = [api.upload(f"mix-{number}.wav", data) for number, data in enumerate(mixes)]
    refs = [api.upload(f"reference-{number}.wav", data) for number, data in enumerate(references)]
    with processes_of(server) as started:
        job_id = api.settled(api.start(targets, refs)["job_id"])["job_id"]
        # Two mixes are asked for while nobody else works: each gets a process of its own
        code, waiting = api.details(job_id, targets[0]["file_id"])
        assert code == 202 and waiting["items"][0]["details"] == {"state": "queued"}
        code, waiting = api.details(job_id, targets[2]["file_id"])
        assert code == 202 and waiting["items"][2]["details"]["state"] in ("queued", "running", "done")
        first, third = api.measured(job_id, 0), api.measured(job_id, 2)
    # One analysis, three mixes, two measurements: the references were never analyzed again
    assert [process.exitcode for process in started] == [0] * 6
    items = api.status(job_id)["items"]
    for index, data in ((0, mixes[0]), (2, mixes[2])):
        details = items[index]["details"]
        assert details["state"] == "done"
        assert details["before"] == prepared(data, tmp_path / f"prepared-{index}")
        assert details["after"] == loudness_of(api.client.get(items[index]["wav24"]).content)
    assert first["before"] != third["before"] and "details" not in items[1]
    # The shared profile was not touched: no reference was analyzed again for the measurements
    assert client.get(api.status(job_id)["profile"]).content == profile_bytes_of(references)


@pytest.mark.parametrize(
    ("name", "mix", "reference", "short"),
    [
        ("a mono reference", stereo(1, 4), stereo(2, 4, channels=1), False),
        ("a mix in mono", stereo(1, 3, channels=1), stereo(2, 4), False),
        ("a mix too short to measure", stereo(1, 0.3), stereo(2, 4), True),
    ],
)
def test_details_measure_what_the_library_prepares_from_odd_input(
    server: Server, tmp_path: Path, name: str, mix: bytes, reference: bytes, short: bool
) -> None:
    api, client = server.api, server.client
    target, ref = api.upload("mix.wav", mix), api.upload("reference.wav", reference)
    job_id = api.start(target, ref)["job_id"]
    api.settled(job_id)
    code, _ = api.details(job_id, target["file_id"])
    details = api.measured(job_id, 0)
    status = api.status(job_id)
    [item] = status["items"]
    # Mono counts as two identical channels, as the library prepares it before it masters
    assert code == 202 and details["state"] == "done", name
    assert details["before"] == prepared(mix, tmp_path / "mix"), name
    assert details["after"] == loudness_of(client.get(item["wav24"]).content), name
    # Under 400 ms the gate of the loudness leaves nothing to integrate, which is no error
    assert (details["before"]["integrated_lufs"] is None) is short, details
    assert client.get(status["profile"]).content == profile_bytes_of([reference])
