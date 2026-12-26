# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Upload reservations, disk failures and WAV completeness checks."""

import errno
import io
import os
import struct
import tempfile
import threading
from pathlib import Path
from typing import Any

import pytest

from matchering_web.app import API, COOKIE
from matchering_web.storage import DISK_FULL, File, Rejected, whole

from .helpers import (
    MARKER,
    MB,
    PLENTY,
    Server,
    parts_of,
    serve,
    stand_in,
    stored,
    wav_bytes,
    wave,
)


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
