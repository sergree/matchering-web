# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Synthetic audio, a controllable clock, disk and workers, and the calls that every test needs."""

import io
import json
import os
import struct
import tempfile
import time
import zipfile
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, suppress
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from wave import open as open_wave

import matchering as mg
import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from matchering_web.app import API, COOKIE, create_app
from matchering_web.settings import MB, Settings

RATE = 44100
BASE = "http://127.0.0.1:8360"
MARKER = {"X-Matchering": "1"}
KEYED = {**MARKER, "Idempotency-Key": "key"}
FINAL = frozenset({"done", "partial", "failed", "cancelled"})
OUTPUTS = ("wav16", "wav24", "preview_target", "preview_result")
MASTERS = ("wav16", "wav24")
DEFAULTS = {"eq_strength": 1.0, "dither": True, "float32": False}
# What the server writes after the name of a mix, inside the ZIP and in a download header
LABELS = {"wav16": "Matchering 16-bit", "wav24": "Matchering 24-bit", "wav32": "Matchering 32-bit float"}
PLENTY = 1 << 40
# A song, in Cyrillic: written as escapes so that this file stays ASCII
SONG = "\u041f\u0435\u0441\u043d\u044f"

Server = SimpleNamespace

# Workers for tests. Each lives in a module on sys.path, so that a spawned process can import it too.
IDLE_WORKER = '''"""A worker that writes stand-in outputs, reports the first stage, and stays until it is stopped."""

import os
import time


def wait(task, sender):
    root = os.path.dirname(os.path.dirname(task.target))
    with open(os.path.join(root, "started.txt"), "a", encoding="utf-8") as log:
        log.write(task.target + "\\n")
    for path in (task.wav16, task.wav24, task.preview_target, task.preview_result):
        with open(path, "wb") as output:
            output.write(b"still being written")
    sender.send(("stage", "2003: Loading and analysis"))
    time.sleep(300)
'''
LIAR_WORKER = '''"""A worker that reports an outcome it did not reach, or dies instead of leaving normally."""

import os


def done_then_die(task, sender):
    for path in (task.wav16, task.wav24, task.preview_target, task.preview_result):
        with open(path, "wb") as output:
            output.write(b"not a real master")
    sender.send(("done", None))
    sender.close()
    os._exit(3)


def done_without_files(task, sender):
    sender.send(("done", None))
    sender.close()


def error_then_die(task, sender):
    sender.send(("error", (4005, "The TARGET and REFERENCE files are the same. They must be different")))
    sender.close()
    os._exit(1)


def error_without_code(task, sender):
    sender.send(("error", (None, "The worker is unhappy, and that is all it says")))
    sender.close()
'''
HANDLER_WORKER = '''"""A worker that says whether its process ignores Ctrl+C, and ends."""

import signal


def seen(task, sender):
    sender.send(("seen", signal.getsignal(signal.SIGINT) is signal.SIG_IGN))
    sender.close()
'''
# Stand-ins for a job with several mixes. A worker for mixes tells them apart by the folder of its outputs,
# and a worker for the analysis copies a profile that the real library wrote.
ALBUM_WORKER = '''"""Stand-ins for the steps of a job with several mixes."""

import os
import shutil
import time
import wave

TEMPLATE = $PROFILE
SAME = $SAME
SILENT = $SILENT
PATHS = ("wav16", "wav24", "preview_target", "preview_result")


def clip(path):
    with wave.open(path, "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(44100)
        output.writeframes((os.path.basename(path).encode() * 20)[:400])


def finish(task, sender):
    for name in PATHS:
        clip(getattr(task, name))
    sender.send(("done", None))
    sender.close()


def begin(task, sender, code):
    for name in PATHS:
        with open(getattr(task, name), "wb") as output:
            output.write(b"still being written")
    sender.send(("stage", code))


def second(task):
    return os.path.basename(os.path.dirname(task.wav16)) == "02"


def hold_second(task, sender):
    if second(task):
        begin(task, sender, "2005: Matching the frequency response")
        time.sleep(300)
    finish(task, sender)


def fail_second(task, sender):
    if second(task):
        sender.send(("error", (4005, SAME)))
        sender.close()
        return
    finish(task, sender)


def die_second(task, sender):
    if second(task):
        begin(task, sender, "2004: Matching the levels")
        os._exit(3)
    finish(task, sender)


def cut_second(task, sender):
    """Leave WAVs that end early, the way a writer on a full disk does, once the test lets it go."""
    if not second(task):
        finish(task, sender)
        return
    begin(task, sender, "2008: Exporting the results")
    root = os.path.dirname(os.path.dirname(task.target))
    while not os.path.exists(os.path.join(root, "release")):
        time.sleep(0.01)
    for name in PATHS:
        clip(getattr(task, name))
        with open(getattr(task, name), "r+b") as output:
            output.truncate(200)
    sender.send(("done", None))
    sender.close()


def wait_at(task, sender, place):
    """Finish every mix, the one in the given folder only once the test lets it go."""
    if os.path.basename(os.path.dirname(task.wav16)) == place:
        begin(task, sender, "2003: Loading and analysis")
        root = os.path.dirname(os.path.dirname(task.target))
        while not os.path.exists(os.path.join(root, "release")):
            time.sleep(0.01)
    finish(task, sender)


def wait_first(task, sender):
    wait_at(task, sender, "01")


def wait_last(task, sender):
    wait_at(task, sender, "03")


def scan(task, sender):
    for path in task.references:
        sender.send(("reference", path))
    shutil.copyfile(TEMPLATE, task.profile)
    sender.send(("done", None))
    sender.close()


def whole_then_die(task, sender):
    """Leave whole files, say done, and die instead of leaving normally."""
    for name in PATHS:
        clip(getattr(task, name))
    sender.send(("done", None))
    sender.close()
    os._exit(3)


def done_and_stay(task, sender):
    """Leave whole files, say done, close the pipe, and not leave at all."""
    for name in PATHS:
        clip(getattr(task, name))
    sender.send(("done", None))
    sender.close()
    time.sleep(300)


def scan_without_profile(task, sender):
    for path in task.references:
        sender.send(("reference", path))
    sender.send(("done", None))
    sender.close()


def scan_and_die(task, sender):
    scan(task, sender)
    os._exit(1)


def hold_reference(task, sender, place):
    for path in task.references[:place]:
        sender.send(("reference", path))
    time.sleep(300)


def hold_first_reference(task, sender):
    hold_reference(task, sender, 1)


def hold_second_reference(task, sender):
    hold_reference(task, sender, 2)


def fail_second_reference(task, sender):
    for path in task.references:
        sender.send(("reference", path))
    sender.send(("error", (4109, SILENT)))
    sender.close()


def die_reference(task, sender):
    sender.send(("reference", task.references[0]))
    os._exit(2)
'''
# Stand-ins for the process that measures one finished mix. They measure nothing: their numbers belong to no track.
DETAILS_WORKER = '''"""Stand-ins for the process that measures one finished mix for its Details."""

import os
import shutil
import time

TEMPLATE = $PROFILE
BEFORE = {"integrated_lufs": -18.4, "true_peak_db": -4.7}
AFTER = {"integrated_lufs": -12.9, "true_peak_db": -0.3}


LOST_MIX = "Traceback (most recent call last): the mix could not be read"
LOST_MASTER = "Traceback (most recent call last): the master could not be read"


def finish(task, sender):
    outcome = {"before": BEFORE, "after": AFTER, "failures": {}}
    if task.reference is not None:
        shutil.copyfile(TEMPLATE, task.profile)
        outcome["profile"] = True
    sender.send(("measured", outcome))
    sender.close()


def begin(task):
    root = os.path.dirname(os.path.dirname(task.target))
    with open(os.path.join(root, "measuring.txt"), "a", encoding="utf-8") as log:
        log.write(task.target + "\\n")


def hold(task, sender):
    """Say that it started, and stay until it is stopped."""
    begin(task)
    time.sleep(300)


def die(task, sender):
    begin(task)
    os._exit(3)


def crash(task, sender):
    sender.send(("crash", "Traceback (most recent call last): the stand-in failed on purpose"))
    sender.close()


def no_loudness(task, sender):
    """Measure neither half, make the profile all the same, and say why each half is missing."""
    outcome = {"failures": {"before": LOST_MIX, "after": LOST_MASTER}}
    if task.reference is not None:
        shutil.copyfile(TEMPLATE, task.profile)
        outcome["profile"] = True
    sender.send(("measured", outcome))
    sender.close()


def no_before(task, sender):
    """The mix cannot be read again; its master and the profile can."""
    outcome = {"after": AFTER, "failures": {"before": LOST_MIX}}
    if task.reference is not None:
        shutil.copyfile(TEMPLATE, task.profile)
        outcome["profile"] = True
    sender.send(("measured", outcome))
    sender.close()


def no_after(task, sender):
    """The master cannot be read; the mix and the profile can."""
    outcome = {"before": BEFORE, "failures": {"after": LOST_MASTER}}
    if task.reference is not None:
        shutil.copyfile(TEMPLATE, task.profile)
        outcome["profile"] = True
    sender.send(("measured", outcome))
    sender.close()


def no_profile(task, sender):
    outcome = {"before": BEFORE, "after": AFTER, "failures": {"profile": "Traceback (most recent call last): no profile"}}
    sender.send(("measured", outcome))
    sender.close()


def false_profile(task, sender):
    """Say that the profile was saved, and leave none of it."""
    outcome = {"before": BEFORE, "after": AFTER, "profile": True}
    sender.send(("measured", outcome))
    sender.close()
'''


def render(signal: np.ndarray, subtype: str = "PCM_16", rate: int = RATE) -> bytes:
    buffer = io.BytesIO()
    sf.write(buffer, signal, rate, format="WAV", subtype=subtype)
    return buffer.getvalue()


def signal_of(seconds: float, seed: int, channels: int = 1, rate: int = RATE) -> np.ndarray:
    """A deterministic signal with a little noise: every channel gets a tone of its own."""
    rng = np.random.RandomState(seed)
    frames = round(seconds * rate)
    axis = np.arange(frames) / rate
    return np.stack(
        [
            0.4 * np.sin(2 * np.pi * (110 + 40 * seed + 55 * index) * axis) + 0.02 * rng.randn(frames)
            for index in range(channels)
        ],
        axis=1,
    )


def wav_bytes(seconds: float, seed: int, channels: int = 1, subtype: str = "PCM_16", rate: int = RATE) -> bytes:
    return render(signal_of(seconds, seed, channels, rate), subtype, rate)


def twins(seed: int, seconds: float, first: str = "PCM_16", second: str = "FLOAT") -> tuple[bytes, bytes]:
    """One stereo signal in two encodings: other bytes, the very same decoded audio.

    The samples sit on whole 16-bit steps, so none of the encodings rounds anything.
    """
    frames = round(seconds * RATE)
    tone = np.stack(
        [0.3 * np.sin(2 * np.pi * (110 + 40 * seed + 55 * index) * np.arange(frames) / RATE) for index in range(2)],
        axis=1,
    )
    return render(np.round(tone * 32768) / 32768, first), render(np.round(tone * 32768) / 32768, second)


def near_twins(seed: int, seconds: float, first: str = "PCM_24", second: str = "FLOAT") -> tuple[bytes, bytes]:
    """One noisy stereo signal in two encodings: other bytes, and audio that rounds differently."""
    signal = signal_of(seconds, seed, channels=2)
    return render(signal, first), render(signal, second)


def silent_bytes(seconds: float, channels: int = 2) -> bytes:
    """A correct WAV with nothing but silence: only decoding the whole track shows the problem."""
    return render(np.zeros((round(seconds * RATE), channels)))


def nan_bytes() -> bytes:
    """Render a WAV with a valid header and nothing but NaN samples."""
    buffer = io.BytesIO()
    sf.write(buffer, np.full((RATE, 2), np.nan, dtype=np.float32), RATE, format="WAV", subtype="FLOAT")
    return buffer.getvalue()


def profile_bytes() -> bytes:
    """A real profile of one short track, for workers that stand in for the analysis."""
    with tempfile.TemporaryDirectory(prefix="mgw-profile-") as folder:
        source, target = os.path.join(folder, "reference.wav"), os.path.join(folder, "shared.mgprofile")
        sf.write(source, signal_of(1, seed=9, channels=2), RATE, format="WAV", subtype="PCM_16")
        mg.analyze(source, config=mg.Config(temp_folder=folder)).save(target)
        return Path(target).read_bytes()


def profile_bytes_of(
    tracks: Sequence[bytes],
    levels: list[float] | None = None,
    frequencies: list[float] | None = None,
    config: Any = None,
) -> bytes:
    """A real profile of the given tracks, made with the weights and the settings that the library keeps in it."""
    with tempfile.TemporaryDirectory(prefix="mgw-profile-") as folder:
        paths = []
        for number, data in enumerate(tracks):
            path = os.path.join(folder, f"reference-{number}.wav")
            Path(path).write_bytes(data)
            paths.append(path)
        profile = mg.analyze(
            paths,
            config=config or mg.Config(temp_folder=folder),
            reference_weights_levels=levels,
            reference_weights_frequencies=frequencies,
        )
        target = os.path.join(folder, "shared.mgprofile")
        profile.save(target)
        return Path(target).read_bytes()


def changed_profile(data: bytes, **fields: Any) -> bytes:
    """The same profile with some of its values at the top replaced."""
    return json.dumps({**json.loads(data), **fields}).encode()


def widened_profile(data: bytes, count: int) -> bytes:
    """A profile whose one reference is listed `count` times: as long as one the library made from that many tracks."""
    document = json.loads(data)
    document["references"] = document["references"] * count
    return json.dumps(document).encode()


def master_directly(
    folder: Path, mix: bytes, right: bytes | list[bytes] | Path, settings: dict[str, Any] | None = None
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Master one mix by one plain call of the library, from audio references or from a profile file.

    Return what it wrote, by the kind of the server, and the graph it reported.
    """
    chosen: dict[str, Any] = {**DEFAULTS, **(settings or {})}
    strength: float = chosen["eq_strength"]
    dither: bool = chosen["dither"]
    float32: bool = chosen["float32"]
    folder.mkdir()
    (folder / "mix.wav").write_bytes(mix)
    reference: Any
    if isinstance(right, Path):
        reference = right
    else:
        reference = []
        for number, data in enumerate([right] if isinstance(right, bytes) else right):
            (folder / f"reference-{number}.wav").write_bytes(data)
            reference.append(folder / f"reference-{number}.wav")
    results: list[mg.Result] = [
        mg.pcm16(folder / "wav16.wav", dither=dither),
        mg.pcm24(folder / "wav24.wav", dither=dither),
    ]
    if float32:
        results.append(mg.Result(folder / "wav32.wav", "FLOAT", use_limiter=False, normalize=False))
    report = mg.process(
        folder / "mix.wav",
        reference,
        results,
        config=mg.Config(temp_folder=str(folder), eq_strength=strength),
        preview_target=mg.pcm16(folder / "preview_target.wav", dither=dither),
        preview_result=mg.pcm16(folder / "preview_result.wav", dither=dither),
    )
    full = report.to_dict()
    kinds = ("wav16", "wav24", "preview_target", "preview_result", *(("wav32",) if float32 else ()))
    return {kind: (folder / f"{kind}.wav").read_bytes() for kind in kinds}, {
        name: full[name] for name in ("eq", "limiter")
    }


def assert_same(sent: bytes, expected: bytes, kind: str) -> None:
    """Two files hold the very same master. A float WAV is compared by its samples: its PEAK chunk notes the time."""
    if kind != "wav32":
        assert sent == expected
        return
    info, other = sf.info(io.BytesIO(sent)), sf.info(io.BytesIO(expected))
    assert (info.samplerate, info.channels, info.frames, info.subtype) == (
        other.samplerate,
        other.channels,
        other.frames,
        other.subtype,
    )
    assert info.subtype == "FLOAT" and info.samplerate == RATE and info.channels == 2
    assert np.array_equal(
        sf.read(io.BytesIO(sent), always_2d=True)[0], sf.read(io.BytesIO(expected), always_2d=True)[0]
    )


def assert_download(response: Any, data: bytes, kind: str, media_type: str = "audio/wav") -> None:
    """One file came whole, as the kind of file it is, and is the very file that the direct call wrote."""
    assert response.status_code == 200
    assert response.headers["content-type"] == media_type
    assert response.headers["content-disposition"].startswith("attachment; filename=")
    assert len(response.content) == int(response.headers["content-length"])
    if media_type == "audio/wav":
        assert_same(response.content, data, kind)
    else:
        assert response.content == data


def assert_archive(
    response: Any, offered: list[dict[str, bytes]], placed: list[tuple[int, str]], kinds: Sequence[str]
) -> None:
    """The ZIP holds the asked masters of every mix under numbered names, each with all the bytes of its link.

    `offered` holds what the links of the same job gave for every finished mix, and `placed` pairs each of them
    with its number in the request and the stem of its name.
    """
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith("attachment; filename=")
    assert len(response.content) == int(response.headers["content-length"])
    assert len(offered) == len(placed), "one download and one place for every finished mix"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        entries = archive.infolist()
        assert [entry.filename for entry in entries] == [
            f"{place:02d} - {stem} ({LABELS[kind]}).wav" for place, stem in placed for kind in kinds
        ]
        assert len({entry.filename for entry in entries}) == len(entries)
        wanted = [files[kind] for files in offered for kind in kinds]
        for entry, data in zip(entries, wanted, strict=True):
            # The same bytes as the link to that file gives, whatever its encoding
            assert archive.read(entry) == data, entry.filename
            assert entry.compress_type == zipfile.ZIP_STORED


def measuring(server: Server) -> list[str]:
    """Targets that the standing-in measuring process has started on so far."""
    log = server.data / "measuring.txt"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def stand_in(name: str) -> bytes:
    """What the album workers write under this file name: a tiny WAV that carries the name."""
    buffer = io.BytesIO()
    with open_wave(buffer, "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes((name.encode() * 20)[:400])
    return buffer.getvalue()


def chunk(name: bytes, payload: bytes) -> bytes:
    """Build one RIFF chunk with its pad byte."""
    return name + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) & 1 else b"")


def wave(kind: bytes, chunks: list[bytes], size: int | None = None) -> bytes:
    """Build a RIFF/WAVE file from chunks; size replaces the declared RIFF size."""
    inner = b"WAVE" + b"".join(chunks)
    return kind + struct.pack("<I", len(inner) if size is None else size) + inner


def parts_of(data: bytes) -> tuple[bytes, bytes, bytes]:
    """Split a WAV written by soundfile into its fmt chunk, its data chunk, and what follows data."""
    body = data[12:]
    start = 0
    found: dict[bytes, bytes] = {}
    while start + 8 <= len(body):
        length = struct.unpack("<I", body[start + 4 : start + 8])[0]
        found.setdefault(body[start : start + 4], body[start : start + 8 + length + (length & 1)])
        start += 8 + length + (length & 1)
    return found[b"fmt "], found[b"data"], body[start:]


def rf64(fmt: bytes, data: bytes, samples: int) -> bytes:
    """Build an RF64 file: the real sizes live in its ds64 chunk, the usual size fields stay open."""
    payload = data[8:]
    sizes = struct.pack("<QQQI", 4 + 36 + len(fmt) + len(data), len(payload), samples, 0)
    return (
        b"RF64"
        + struct.pack("<I", 0xFFFFFFFF)
        + b"WAVE"
        + chunk(b"ds64", sizes)
        + fmt
        + b"data"
        + struct.pack("<I", 0xFFFFFFFF)
        + payload
    )


class Clock:
    """Stand in for time.time so that a test can skip ahead."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def skip(self, seconds: float) -> None:
        self.now += seconds


One = str | dict[str, Any]
Side = One | Sequence[One]


def _ids(value: Side) -> list[str]:
    """File IDs of one side of a request: an ID, the answer of an upload, or a list of either."""
    items = [value] if isinstance(value, (str, dict)) else list(value)
    return [item if isinstance(item, str) else item["file_id"] for item in items]


class Api:
    """The calls of one client that already has a session."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        response = client.post(f"{API}/session", headers=MARKER)
        assert response.status_code == 200, response.text

    def upload(self, name: str, data: bytes) -> dict[str, Any]:
        response = self.client.post(f"{API}/files", headers=MARKER, files={"file": (name, data, "audio/wav")})
        assert response.status_code == 201, response.text
        return response.json()

    def request(
        self,
        targets: Side,
        references: Side | None = None,
        key: str = "key",
        profile: One | None = None,
        settings: dict[str, Any] | None = None,
    ) -> Any:
        """Send what starts a job, from reference tracks or from one uploaded profile, and leave the answer to the test."""
        body: dict[str, Any] = {"target_ids": _ids(targets)}
        if profile is None:
            body["reference_ids"] = _ids(references or [])
        else:
            body["profile_id"] = _ids(profile)[0]
        if settings is not None:
            body["settings"] = settings
        return self.client.post(f"{API}/jobs", headers={**MARKER, "Idempotency-Key": key}, json=body)

    def start(
        self,
        targets: Side,
        references: Side | None = None,
        key: str = "key",
        profile: One | None = None,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Start a job from reference tracks, or from one uploaded profile when `profile` is given."""
        response = self.request(targets, references, key, profile, settings)
        assert response.status_code == 202, response.text
        return response.json()

    def status(self, job_id: str) -> dict[str, Any]:
        response = self.client.get(f"{API}/jobs/{job_id}")
        assert response.status_code == 200, response.text
        return response.json()

    def cancel(self, job_id: str) -> dict[str, Any]:
        response = self.client.post(f"{API}/jobs/{job_id}/cancel", headers=MARKER)
        assert response.status_code == 200, response.text
        return response.json()

    def details(self, job_id: str, target_id: str) -> tuple[int, dict[str, Any]]:
        """Ask for the Details of one mix; the code tells whether the answer waits or is final.

        The code and the body have to agree in every answer: 200 exactly when the state of this mix is final.
        """
        response = self.client.post(f"{API}/jobs/{job_id}/items/{target_id}/details", headers=MARKER)
        assert response.status_code in (202, 200), response.text
        shown = response.json()
        entry = next(item for item in shown["items"] if item["target_id"] == target_id)
        final = entry["details"]["state"] in ("done", "failed")
        assert (response.status_code == 200) == final, (response.status_code, entry)
        return response.status_code, shown

    def measured(self, job_id: str, index: int, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the Details of one mix are over, well or not."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            details = self.status(job_id)["items"][index].get("details")
            if details is not None and details["state"] in ("done", "failed"):
                return details
            time.sleep(0.005)
        raise AssertionError(f"The Details of mix {index + 1} of job {job_id} never ended: {details}")

    def settled(self, job_id: str, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the job can no longer change."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(job_id)
            if status["state"] in FINAL:
                return status
            time.sleep(0.01)
        raise AssertionError(f"Job {job_id} did not finish: {status}")

    def at_item(
        self, job_id: str, index: int, state: str, stage: str | None = None, timeout: float = 60.0
    ) -> dict[str, Any]:
        """Poll until one mix of the job reports the state, and the stage when one is given."""
        wanted = f"{stage or state}"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(job_id)
            item = status["items"][index]
            if item["state"] == state and stage in (None, item.get("stage")):
                return status
            assert status["state"] not in FINAL, f"Job {job_id} ended before mix {index + 1} is {wanted}: {status}"
            time.sleep(0.005)
        raise AssertionError(f"Mix {index + 1} of job {job_id} never reached {wanted}: {status}")

    def at_stage(self, job_id: str, stage: str, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the only running mix of the job reports the stage."""
        return self.at_item(job_id, 0, "running", stage, timeout)

    def at_job_stage(self, job_id: str, stage: str, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the running job reports the stage of its own."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(job_id)
            if status.get("stage") == stage:
                return status
            assert status["state"] not in FINAL, f"Job {job_id} ended before {stage}: {status}"
            time.sleep(0.005)
        raise AssertionError(f"Job {job_id} never reached {stage}: {status}")

    def at_reference(self, job_id: str, index: int, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the running job says that it is analyzing the reference at this place, from 1."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(job_id)
            if status.get("reference_index") == index:
                return status
            assert status["state"] not in FINAL, f"Job {job_id} ended before reference {index}: {status}"
            time.sleep(0.005)
        raise AssertionError(f"Job {job_id} never analyzed reference {index}: {status}")


def library_message(code: int) -> str:
    """The text that the library sends with one of its error codes."""
    return mg.ModuleError(mg.Code(code)).message


def serve(folder: Path, *, allowed_host: str | None = None, **limits: int) -> Generator[Server, None, None]:
    """Run one server on a temporary data directory with a frozen clock and a disk of its own."""
    values = {
        "data_dir": str(folder / "data"),
        "max_upload_bytes": MB,
        "max_length_sec": 30,
        "max_decoded_bytes": 3 * MB,
        "max_files": 8,
        "max_total_bytes": 16 * MB,
        "max_total_decoded_bytes": 48 * MB,
        "disk_reserve_bytes": MB,
        "ttl_sec": 600,
        **limits,
    }
    app = create_app(Settings(**values, allowed_host=allowed_host))
    clock = Clock()
    # The real disk is never filled: the server asks this place how much room it has
    space = SimpleNamespace(free=PLENTY)
    with TestClient(app, base_url=BASE) as client:
        app.state.storage.clock = clock
        app.state.storage.free = lambda path: space.free
        yield Server(
            app=app,
            client=client,
            clock=clock,
            data=folder / "data",
            api=Api(client),
            storage=app.state.storage,
            jobs=app.state.jobs,
            space=space,
            reserve=values["disk_reserve_bytes"],
        )


def worker_of(server: Server, timeout: float = 60.0) -> BaseProcess:
    """Wait until the worker process of the running step exists and return it."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        process = server.jobs.process
        if process is not None:
            return process
        time.sleep(0.005)
    raise AssertionError("No worker process started")


@contextmanager
def processes_of(server: Server) -> Generator[list[BaseProcess], None, None]:
    """Collect every worker process that the server starts while the block runs."""
    seen: list[BaseProcess] = []
    start = server.jobs._start

    def record(*args: Any, **kwargs: Any) -> tuple[Any, BaseProcess]:
        receiver, process = start(*args, **kwargs)
        seen.append(process)
        return receiver, process

    with patch.object(server.jobs, "_start", record):
        yield seen


def hidden_link(server: Server, job_id: str, index: int = 0) -> str:
    """The link to a real output of a mix, although the API has not given it out (yet)."""
    session = server.storage.session(server.client.cookies.get(COOKIE))
    assert session is not None
    job = server.jobs.lookup(session, job_id)
    assert job is not None
    return f"{API}/jobs/{job_id}/files/{next(iter(job.items[index].files.values())).output_id}"


def starts(server: Server) -> list[str]:
    """Inputs of the jobs that the idle worker has started so far."""
    log = server.data / "started.txt"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def until(condition: Callable[[], object], timeout: float = 60.0) -> None:
    """Wait for a state that another thread or process reports, so that no test depends on speed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.005)
    raise AssertionError("The state never came")


def gone(server: Server, path: str, timeout: float = 10.0) -> bool:
    """Wait until a cleanup has removed a path below the data directory."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not (server.data / path).exists():
            return True
        time.sleep(0.01)
    return False


def stored(server: Server) -> list[str]:
    """Names of the uploads and job folders that are still on disk."""
    names = [f"files/{path.name}" for path in (server.data / "files").iterdir()]
    return sorted(names + [f"jobs/{path.name}" for path in (server.data / "jobs").iterdir()])


def multipart(data: bytes, piece: int = 64 * 1024) -> list[bytes]:
    """Wrap one file in a multipart body and cut it into network-sized pieces."""
    head = b'--bound\r\nContent-Disposition: form-data; name="file"; filename="mix.wav"\r\n'
    body = head + b"Content-Type: audio/wav\r\n\r\n" + data + b"\r\n--bound--\r\n"
    return [body[start : start + piece] for start in range(0, len(body), piece)]


def streamed_post(client: TestClient, cookie: str, pieces: Sequence[bytes | None]) -> tuple[int, bytes]:
    """Call the app with a body that arrives in parts and has no Content-Length.

    A None piece cuts the connection off, like a client that leaves mid-upload.
    """
    assert client.portal is not None
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": f"{API}/files",
        "raw_path": f"{API}/files".encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1:8360"),
            (b"x-matchering", b"1"),
            (b"content-type", b"multipart/form-data; boundary=bound"),
            (b"cookie", f"matchering_session={cookie}".encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8360),
    }
    pending = list(pieces)
    replies: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if not pending or pending[0] is None:
            return {"type": "http.disconnect"}
        piece = pending.pop(0)
        return {"type": "http.request", "body": piece, "more_body": bool(pending)}

    async def send(message: dict[str, Any]) -> None:
        replies.append(message)

    # Nobody is left to answer a request that broke off
    with suppress(Exception):
        client.portal.call(client.app, scope, receive, send)
    status = replies[0]["status"] if replies else 0
    return status, b"".join(message.get("body", b"") for message in replies[1:])
