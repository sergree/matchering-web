# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Jobs and reference profiles: a job that takes one, the one a job gives out, and what they may not do."""

from hashlib import sha256
from pathlib import Path
from types import ModuleType
from urllib.parse import quote, unquote

import matchering as mg
import pytest
from fastapi.testclient import TestClient

from matchering_web.storage import REPORT_BYTES

from .helpers import (
    API,
    BASE,
    RATE,
    Api,
    Server,
    assert_download,
    library_message,
    master_directly,
    processes_of,
    profile_bytes,
    profile_bytes_of,
    render,
    serve,
    signal_of,
    twins,
    wav_bytes,
)


def stereo(seed: int, seconds: float) -> bytes:
    return wav_bytes(seconds, seed=seed, channels=2)


WEIGHTS = [([70, 30], [0, 1]), ([0, 1], [1, 0])]


@pytest.mark.parametrize(("levels", "frequencies"), WEIGHTS)
def test_a_job_with_an_uploaded_profile_masters_like_the_library_would(
    server: Server, tmp_path: Path, levels: list[float], frequencies: list[float]
) -> None:
    api, client = server.api, server.client
    # The second reference once more in another bit depth: by audio the library calls that the same file,
    # by profile there are no samples to compare
    audio, copy = twins(seed=4, seconds=2, first="PCM_24", second="FLOAT")
    references = [stereo(3, 4), audio]
    data = profile_bytes_of(references, levels, frequencies)
    mix = stereo(1, 4)
    target = api.upload("mix.wav", mix)
    profile = api.upload("duo.mgprofile", data)
    settings = {"eq_strength": 0.6, "float32": True}
    with processes_of(server) as started:
        status = api.settled(api.start(target, profile=profile, settings=settings)["job_id"])
    assert status["state"] == "done" and "profile" not in status
    # No analysis and no comparison with the mix: one process for the mix, and that is all
    assert [process.exitcode for process in started] == [0]
    # Both sets of weights are kept the way they were sent, and master the way the library would use them
    (tmp_path / "given.mgprofile").write_bytes(data)
    files, graph = master_directly(tmp_path / "direct", mix, tmp_path / "given.mgprofile", settings)
    [item] = status["items"]
    for kind, expected in files.items():
        assert_download(client.get(item[kind]), expected, kind)
    assert client.get(item["report"]).json() == graph
    # The upload itself is no output of the job
    assert client.get(f"{API}/jobs/{status['job_id']}/files/{profile['file_id']}").status_code == 404
    # A mix that is one of the references in another encoding is mastered by profile
    twin = api.upload("copy.wav", copy)
    by_profile = api.settled(api.start(twin, profile=profile, key="twin")["job_id"])
    assert by_profile["state"] == "done"
    # By audio the library itself refuses that mix, and the server says the same
    refs = [api.upload(f"reference-{number}.wav", piece) for number, piece in enumerate(references)]
    by_audio = api.settled(api.start(twin, refs, "by-audio")["job_id"])
    assert by_audio["state"] == "failed"
    assert by_audio["items"][0]["error"] == {"code": 4005, "message": library_message(4005)}


def test_a_profile_takes_one_place_among_the_files_and_counts_in_their_size(tmp_path: Path) -> None:
    data = profile_bytes_of([stereo(3, 2)])
    # One place among the files: four at the most on this server
    for server in serve(tmp_path, max_files=4):
        api = server.api
        mixes = [api.upload(f"mix-{number}.wav", wav_bytes(0.5, seed=number)) for number in range(4)]
        profile = api.upload("one.mgprofile", data)
        refused = api.request(mixes, profile=profile)
        assert (refused.status_code, refused.json()) == (
            422,
            {
                "code": "too_many_files",
                "message": "A job can include up to 4 files, counting both mixes and references.",
            },
        )
        assert api.request(mixes[:3], profile=profile).status_code == 202
    # Its bytes count in the size of them all, where a short reference of audio would have fit
    wide = wav_bytes(1.66, seed=1, channels=2, subtype="PCM_24")
    small = stereo(2, 0.3)
    assert len(wide) + len(small) <= 500_000 < len(wide) + len(data)
    for server in serve(tmp_path, max_total_bytes=500_000):
        api = server.api
        target = api.upload("mix.wav", wide)
        reference = api.upload("reference.wav", small)
        profile = api.upload("one.mgprofile", data)
        assert api.request(target, reference).status_code == 202
        refused = api.request(target, profile=profile, key="profile")
        assert (refused.status_code, refused.json()) == (
            422,
            {"code": "album_too_large", "message": "The combined file size exceeds 0 MiB."},
        )


def test_the_shared_profile_is_given_out_only_once_a_mix_proves_it(server: Server, album: ModuleType) -> None:
    api, jobs = server.api, server.jobs
    jobs.worker, jobs.analyzer = album.wait_first, album.scan
    mixes = [api.upload(f"mix-{number}.wav", wav_bytes(4, seed=number, channels=2)) for number in (1, 2)]
    refs = [api.upload(f"reference-{number}.wav", wav_bytes(4, seed=number, channels=2)) for number in (9, 8)]
    job_id = api.start(mixes, refs)["job_id"]
    assert "profile" not in api.status(job_id)
    # The analysis wrote the profile, but no mix was mastered with it yet
    held = api.at_stage(job_id, "loading")
    assert held["stage"] == "mastering" and "profile" not in held
    (server.data / "release").touch()
    status = api.settled(job_id)
    assert status["state"] == "done" and status["profile"].startswith(f"{API}/jobs/{job_id}/files/")
    response = server.client.get(status["profile"])
    name = f"reference-9 + 1 more [{sha256(response.content).hexdigest()[:6]}].mgprofile"
    assert (response.headers["content-type"], response.headers["content-disposition"]) == (
        "application/json",
        f"attachment; filename=\"{name}\"; filename*=utf-8''{quote(name)}",
    )
    assert response.content == profile_bytes()
    # A job whose references never made a profile has none to give
    jobs.analyzer = album.fail_second_reference
    failed = api.settled(api.start(mixes, refs, "broken")["job_id"])
    assert failed["state"] == "failed" and "profile" not in failed


def test_the_profile_of_an_album_is_what_the_library_makes_and_masters_the_same(server: Server, tmp_path: Path) -> None:
    api, client = server.api, server.client
    references = [stereo(9, 4), wav_bytes(3, seed=8, channels=2, rate=48000)]
    targets = [api.upload("mix.wav", stereo(1, 4)), api.upload("other.wav", stereo(2, 3))]
    refs = [api.upload(f"reference-{number}.wav", piece) for number, piece in enumerate(references)]
    status = api.settled(api.start(targets, refs)["job_id"])
    assert status["state"] == "done"
    response = client.get(status["profile"])
    assert_download(response, response.content, "profile", "application/json")
    name = f"reference-0 + 1 more [{sha256(response.content).hexdigest()[:6]}].mgprofile"
    assert response.headers["content-disposition"].startswith(f'attachment; filename="{name}"')
    # The very file that the library makes of the same references, which it reads back without a name
    assert response.content == profile_bytes_of(references)
    (tmp_path / "shared.mgprofile").write_bytes(response.content)
    profile = mg.Profile.load(tmp_path / "shared.mgprofile")
    assert len(profile.analyses) == 2 and profile.internal_sample_rate == RATE and profile.fft_size == 4096
    # A new session masters a new mix from the downloaded file, to the bytes that its references give
    stranger = Api(TestClient(server.app, base_url=BASE))
    mix = stereo(5, 3)
    target = stranger.upload("mix.wav", mix)
    given = stranger.upload("mine.MGPROFILE", response.content)
    again = stranger.settled(stranger.start(target, profile=given)["job_id"])
    files, _ = master_directly(tmp_path / "direct", mix, references)
    [item] = again["items"]
    assert again["state"] == "done" and "profile" not in again
    for kind, expected in files.items():
        assert_download(stranger.client.get(item[kind]), expected, kind)


def test_error_4107_during_mastering_affects_only_the_current_mix(server: Server) -> None:
    api = server.api
    profile = api.upload("valid.mgprofile", profile_bytes())
    # Squaring these samples overflows even though the shared profile is valid
    bad = api.upload("extreme.wav", render(signal_of(1, seed=1, channels=2) * 1e200, "DOUBLE"))
    good = api.upload("valid.wav", stereo(1, 3))
    status = api.settled(api.start([bad, good], profile=profile)["job_id"])
    assert status["state"] == "partial"
    assert status["items"][0]["error"] == {"code": 4107, "message": library_message(4107)}
    assert status["items"][1]["state"] == "done"


def test_the_room_a_job_needs_covers_the_shared_profile(server: Server) -> None:
    api = server.api
    # Six references make a profile far larger than the room to spare that is asked for a graph
    references = [stereo(20 + number, 3) for number in range(6)]
    targets = [api.upload("mix.wav", stereo(1, 3))]
    refs = [api.upload("音" * 100 + f"{number}.wav", data) for number, data in enumerate(references)]
    status = api.settled(api.start(targets, refs)["job_id"])
    assert status["state"] == "done"
    response = server.client.get(status["profile"])
    profile = response.content
    name = unquote(response.headers["content-disposition"].split("filename*=utf-8''")[1])
    assert name.startswith("音") and name.endswith(f" + 5 more [{sha256(profile).hexdigest()[:6]}].mgprofile")
    assert len(name.encode()) <= 255
    assert len(profile) > REPORT_BYTES
    folder = server.data / "jobs" / status["job_id"]
    # With one byte less than the job really wrote free above the reserve of the disk, the same job is refused
    written = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    server.space.free = written - 1 + server.reserve
    refused = api.request(targets, refs, "room")
    assert (refused.status_code, refused.json()["code"]) == (507, "not_enough_space")
