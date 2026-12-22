# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Synthetic audio, a controllable clock and worker, and the calls that every test needs."""

import io
import struct
import time
from collections.abc import Generator, Sequence
from contextlib import suppress
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from matchering_web.app import API, create_app
from matchering_web.settings import MB, Settings

RATE = 44100
BASE = "http://127.0.0.1:8360"
MARKER = {"X-Matchering": "1"}
KEYED = {**MARKER, "Idempotency-Key": "key"}
FINAL = frozenset({"done", "failed", "cancelled"})
OUTPUTS = ("wav16", "wav24", "preview_target", "preview_result")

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
    sender.send(("error", "4005: The TARGET and REFERENCE files are the same. They must be different"))
    sender.close()
    os._exit(1)
'''


def wav_bytes(seconds: float, seed: int, channels: int = 1, subtype: str = "PCM_16", rate: int = RATE) -> bytes:
    """Render a deterministic signal with a little noise: every channel gets a tone of its own."""
    rng = np.random.RandomState(seed)
    frames = round(seconds * rate)
    axis = np.arange(frames) / rate
    signal = np.stack(
        [
            0.4 * np.sin(2 * np.pi * (110 + 40 * seed + 55 * index) * axis) + 0.02 * rng.randn(frames)
            for index in range(channels)
        ],
        axis=1,
    )
    buffer = io.BytesIO()
    sf.write(buffer, signal, rate, format="WAV", subtype=subtype)
    return buffer.getvalue()


def nan_bytes() -> bytes:
    """Render a WAV with a valid header and nothing but NaN samples."""
    buffer = io.BytesIO()
    sf.write(buffer, np.full((RATE, 2), np.nan, dtype=np.float32), RATE, format="WAV", subtype="FLOAT")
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

    def start(self, target_id: str, reference_id: str, key: str = "key") -> dict[str, Any]:
        body = {"target_ids": [target_id], "reference_ids": [reference_id]}
        response = self.client.post(f"{API}/jobs", headers={**MARKER, "Idempotency-Key": key}, json=body)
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

    def settled(self, job_id: str, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the job can no longer change."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(job_id)
            if status["state"] in FINAL:
                return status
            time.sleep(0.01)
        raise AssertionError(f"Job {job_id} did not finish: {status}")

    def at_stage(self, job_id: str, stage: str, timeout: float = 60.0) -> dict[str, Any]:
        """Poll until the running job reports the stage."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(job_id)
            if status["items"][0].get("stage") == stage:
                return status
            assert status["state"] not in FINAL, f"Job {job_id} ended before {stage}: {status}"
            time.sleep(0.005)
        raise AssertionError(f"Job {job_id} never reached {stage}: {status}")


def serve(folder: Path, **limits: int) -> Generator[Server, None, None]:
    """Run one server on a temporary data directory with a frozen clock."""
    values = {
        "data_dir": str(folder / "data"),
        "max_upload_bytes": MB,
        "max_length_sec": 30,
        "max_decoded_bytes": 3 * MB,
        "ttl_sec": 600,
        **limits,
    }
    app = create_app(Settings(**values))
    clock = Clock()
    with TestClient(app, base_url=BASE) as client:
        app.state.storage.clock = clock
        yield Server(
            app=app,
            client=client,
            clock=clock,
            data=folder / "data",
            api=Api(client),
            storage=app.state.storage,
            jobs=app.state.jobs,
        )


def worker_of(server: Server, timeout: float = 60.0) -> BaseProcess:
    """Wait until the worker process of the running job exists and return it."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        process = server.jobs.process
        if process is not None:
            return process
        time.sleep(0.005)
    raise AssertionError("No worker process started")


def starts(server: Server) -> list[str]:
    """Inputs of the jobs that the idle worker has started so far."""
    log = server.data / "started.txt"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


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
