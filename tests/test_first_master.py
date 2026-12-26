# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The whole way from two uploads to four WAV files, checked against a direct library call."""

import io
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import matchering as mg
import numpy as np
import soundfile as sf

from matchering_web.app import API
from matchering_web.worker import Task, master

from .helpers import OUTPUTS, RATE, Server, processes_of, render, signal_of, wav_bytes

if TYPE_CHECKING:
    from matchering_web.worker import PipeEnd


def master_directly(folder: Path, mix: bytes, reference: bytes) -> dict[str, bytes]:
    """Master the same pair with one plain call of the library."""
    folder.mkdir()
    (folder / "mix.wav").write_bytes(mix)
    (folder / "reference.wav").write_bytes(reference)
    mg.process(
        target=folder / "mix.wav",
        reference=folder / "reference.wav",
        results=[mg.pcm16(folder / "wav16.wav"), mg.pcm24(folder / "wav24.wav")],
        preview_target=mg.pcm16(folder / "preview_target.wav"),
        preview_result=mg.pcm16(folder / "preview_result.wav"),
    )
    return {kind: (folder / f"{kind}.wav").read_bytes() for kind in OUTPUTS}


def assert_same_audio(sent: bytes, expected: bytes) -> None:
    info, other = sf.info(io.BytesIO(sent)), sf.info(io.BytesIO(expected))
    assert (info.samplerate, info.channels, info.frames, info.subtype) == (
        other.samplerate,
        other.channels,
        other.frames,
        other.subtype,
    )
    decoded = sf.read(io.BytesIO(sent), always_2d=True)[0]
    plain = sf.read(io.BytesIO(expected), always_2d=True)[0]
    assert np.array_equal(decoded, plain)
    # The two channels must stay different signals from the upload to the master
    assert not np.array_equal(plain[:, 0], plain[:, 1]), "the test pair is not real stereo"


def test_two_mixes_mastered_with_one_uploaded_reference(server: Server, tmp_path: Path) -> None:
    api, client, clock = server.api, server.client, server.clock
    mix = wav_bytes(4, seed=1, channels=2)
    clipped = render(3 * signal_of(3, seed=2, channels=2))
    reference = wav_bytes(4, seed=3, channels=2)
    # Equal names must not mix the files up
    first, ref = api.upload("track.wav", mix), api.upload("track.wav", reference)
    assert first == {
        "file_id": first["file_id"],
        "name": "track.wav",
        "size": len(mix),
        "format": "WAV",
        "subtype": "PCM_16",
        "sample_rate": RATE,
        "channels": 2,
        "frames": 4 * RATE,
        "duration": 4.0,
    }
    assert ref["file_id"] != first["file_id"]
    # An upload starts no job
    assert len(server.app.state.jobs) == 0 and not list(server.data.joinpath("jobs").iterdir())

    for key, source, target in (("first", mix, first), ("second", clipped, api.upload("other.wav", clipped))):
        with processes_of(server) as started:
            accepted = api.start(target["file_id"], ref["file_id"], key)
            assert accepted["state"] in ("queued", "running")
            status = api.settled(accepted["job_id"])
        assert status["state"] == "done"
        # One mix with one reference goes straight to the library: one process, and it leaves on its own
        assert len(started) == 1 and started[0].exitcode == 0
        assert datetime.fromisoformat(status["expires_at"]) == datetime.fromtimestamp(clock.now + 600, UTC)
        [item] = status["items"]
        assert item["target_id"] == target["file_id"] and item["state"] == "done"
        assert item.get("warnings") == (None if target == first else [3001])
        assert not {"stage", "error"} & item.keys()
        # One mix makes no archive
        assert not {"zip", "error", "stage"} & status.keys()
        for kind, expected in master_directly(tmp_path / key, source, reference).items():
            response = client.get(item[kind])
            assert item[kind].startswith(f"{API}/jobs/{accepted['job_id']}/files/")
            assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
            assert response.headers["content-disposition"].startswith("attachment; filename=")
            assert len(response.content) == int(response.headers["content-length"])
            assert_same_audio(response.content, expected)
        # Cancelling a finished job changes nothing
        assert api.cancel(accepted["job_id"]) == status
    assert len(server.app.state.jobs) == 2


def test_worker_turns_an_unexpected_exception_into_a_crash_report(tmp_path: Path) -> None:
    target, reference = tmp_path / "mix.wav", tmp_path / "reference.wav"
    target.write_bytes(wav_bytes(4, seed=4))
    reference.write_bytes(wav_bytes(4, seed=5))
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the library needs a folder")
    task = Task(
        target=str(target),
        reference=str(reference),
        profile=None,
        candidates=(),
        wav16=str(blocked / "wav16.wav"),
        wav24=str(blocked / "wav24.wav"),
        preview_target=str(blocked / "preview_target.wav"),
        preview_result=str(blocked / "preview_result.wav"),
    )
    sent: list[tuple[str, Any]] = []
    sender = cast("PipeEnd", SimpleNamespace(send=sent.append, close=lambda: None))
    master(task, sender)
    mg.log()
    assert [message[0] for message in sent][-1] == "crash"
    assert "Traceback" in sent[-1][1]
