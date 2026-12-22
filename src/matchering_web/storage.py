# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Sessions, uploaded files, job folders, and how long each of them stays."""

import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import BinaryIO

import soundfile as sf

from .settings import MB, Settings

logger = logging.getLogger(__name__)

ID_BYTES = 32
CHUNK = 1024 * 1024
# The library decodes every input to float64, so each channel frame takes eight bytes
DECODED_FRAME_BYTES = 8
# Sizes that a writer leaves open, and the most chunks a WAV header may make the server walk
OPEN_SIZES = frozenset({0, 0xFFFFFFFF})
MAX_CHUNKS = 4096

OUTPUT_FILES = {
    "wav16": "master-16.wav",
    "wav24": "master-24.wav",
    "preview_target": "preview-target.wav",
    "preview_result": "preview-result.wav",
}
DOWNLOAD_NAMES = {
    "wav16": "{} (Matchering 16-bit).wav",
    "wav24": "{} (Matchering 24-bit).wav",
    "preview_target": "{} preview (original).wav",
    "preview_result": "{} preview (mastered).wav",
}


class Rejected(Exception):
    """An upload that the server does not keep."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TrackInfo:
    """What the header of an uploaded track says."""

    format: str
    subtype: str
    sample_rate: int
    channels: int
    frames: int
    duration: float


@dataclass(eq=False)
class File:
    """One uploaded track."""

    file_id: str
    path: str
    size: int
    name: str
    meta: TrackInfo
    expires_at: float
    pins: int = 0


@dataclass(eq=False)
class Session:
    """One browser or script and everything it owns."""

    token: str
    last_seen: float
    files: dict[str, File] = field(default_factory=dict)
    jobs: dict[str, "JobFolder"] = field(default_factory=dict)


@dataclass(frozen=True)
class Output:
    """One finished WAV of a job."""

    kind: str
    path: str
    filename: str


@dataclass(eq=False)
class JobFolder:
    """The working folder of one job and its inputs."""

    job_id: str
    session: Session
    path: str
    inputs: list[File]
    outputs: dict[str, Output]
    retired: bool = False
    expires_at: float = 0.0


class Storage:
    """Own the data directory and decide what is still there."""

    def __init__(self, settings: Settings, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._settings = settings
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        self._orphans: list[str] = []
        self._files_dir = os.path.join(settings.data_dir, "files")
        self._jobs_dir = os.path.join(settings.data_dir, "jobs")

    def open(self) -> None:
        os.makedirs(self._files_dir, exist_ok=True)
        os.makedirs(self._jobs_dir, exist_ok=True)

    def __len__(self) -> int:
        """Count the sessions that are still known."""
        with self._lock:
            return len(self._sessions)

    def start_session(self, token: str | None) -> tuple[Session, bool]:
        """Continue the session of a cookie or open a new one."""
        with self._lock:
            session = self._sessions.get(token) if token else None
            if session is not None and self._alive(session):
                session.last_seen = self.clock()
                return session, False
            session = Session(new_id(), self.clock())
            self._sessions[session.token] = session
            return session, True

    def session(self, token: str | None) -> Session | None:
        """Find the session of a cookie and count the request as activity."""
        if token is None:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None or not self._alive(session):
                return None
            session.last_seen = self.clock()
            return session

    def add_file(self, session: Session, source: BinaryIO, name: str | None) -> File | None:
        """Copy an upload to disk, check its header, and keep it for the session."""
        file_id = new_id()
        final = os.path.join(self._files_dir, file_id)
        partial = final + ".part"
        size = 0
        try:
            with open(partial, "wb") as target:
                while chunk := source.read(CHUNK):
                    size += len(chunk)
                    target.write(chunk)
            meta = self._inspect(partial)
            os.replace(partial, final)
        except BaseException:
            self._forget(partial)
            raise
        now = self.clock()
        file = File(file_id, final, size, _display_name(name), meta, now + self._settings.ttl_sec)
        with self._lock:
            known = self._sessions.get(session.token) is session and self._alive(session, now)
            if known:
                session.files[file_id] = file
        if not known:
            # The session ended while the upload was still arriving
            self._forget(final)
            return None
        return file

    def file(self, session: Session, file_id: str) -> File | None:
        """Find a file of the session that has not expired yet."""
        with self._lock:
            file = session.files.get(file_id)
            if file is None or self.clock() >= file.expires_at:
                return None
            return file

    def create_job(self, session: Session, inputs: list[File]) -> JobFolder | None:
        """Make an empty job folder and protect its inputs until the job ends."""
        job_id = new_id()
        folder = os.path.join(self._jobs_dir, job_id)
        os.mkdir(folder)
        stem = _stem(inputs[0].name)
        outputs = {}
        for kind, file_name in OUTPUT_FILES.items():
            outputs[new_id()] = Output(kind, os.path.join(folder, file_name), DOWNLOAD_NAMES[kind].format(stem))
        record = JobFolder(job_id, session, folder, inputs, outputs)
        with self._lock:
            now = self.clock()
            ready = self._sessions.get(session.token) is session and self._alive(session, now)
            ready = ready and all(session.files.get(file.file_id) is file and now < file.expires_at for file in inputs)
            if ready:
                for file in inputs:
                    file.pins += 1
                    file.expires_at = now + self._settings.ttl_sec
                session.jobs[job_id] = record
        if not ready:
            self._forget(folder)
            return None
        return record

    def knows(self, folder: JobFolder) -> bool:
        """Tell whether a job folder is still registered with its session."""
        with self._lock:
            return folder.session.jobs.get(folder.job_id) is folder

    def ready(self, folder: JobFolder) -> bool:
        """Tell whether a job folder is registered and within its retrieval period."""
        with self._lock:
            if folder.session.jobs.get(folder.job_id) is not folder:
                return False
            return not folder.retired or self.clock() < folder.expires_at

    def retire(self, folder: JobFolder, keep: bool) -> bool:
        """End a job: start its retrieval period and release its inputs, once.

        Call it before the final state is published. Return whether the folder should be wiped.
        """
        with self._lock:
            if folder.retired:
                return False
            folder.retired = True
            folder.expires_at = self.clock() + self._settings.ttl_sec
            for file in folder.inputs:
                file.pins -= 1
        return not keep

    def wipe(self, folder: JobFolder) -> None:
        """Remove the folder of a job that has nothing to download."""
        self._forget(folder.path)

    def open_output(self, folder: JobFolder, output_id: str) -> tuple[BinaryIO, Output]:
        """Open a finished output, or raise KeyError when it is gone.

        The check and the open share one lock, so a cleanup cannot remove the file in between.
        A download that started in time keeps its handle and ends well.
        """
        with self._lock:
            if folder.session.jobs.get(folder.job_id) is not folder:
                raise KeyError(output_id)
            if folder.retired and self.clock() >= folder.expires_at:
                raise KeyError(output_id)
            output = folder.outputs.get(output_id)
            if output is None:
                raise KeyError(output_id)
            try:
                return open(output.path, "rb"), output
            except FileNotFoundError as error:
                # Removed from disk after the check, for example by a cleanup that just ran
                raise KeyError(output_id) from error

    def cleanup(self) -> None:
        """Remove expired uploads, job folders, and sessions that have nothing left."""
        doomed: list[str] = []
        with self._lock:
            if self._orphans:
                doomed, self._orphans = self._orphans, []
            now = self.clock()
            for session in list(self._sessions.values()):
                dead = not self._alive(session, now)
                for file_id, file in list(session.files.items()):
                    if not file.pins and (dead or file.expires_at <= now):
                        del session.files[file_id]
                        doomed.append(file.path)
                for job_id, job_folder in list(session.jobs.items()):
                    if job_folder.retired and (dead or job_folder.expires_at <= now):
                        del session.jobs[job_id]
                        doomed.append(job_folder.path)
                if dead and not session.jobs:
                    del self._sessions[session.token]
        for path in doomed:
            self._forget(path)

    def _alive(self, session: Session, now: float | None = None) -> bool:
        """A session lasts while it is used, while one of its jobs waits or runs, or while a result can be fetched."""
        now = self.clock() if now is None else now
        if now - session.last_seen < self._settings.ttl_sec:
            return True
        return any(not job.retired or job.expires_at > now for job in session.jobs.values())

    def _inspect(self, path: str) -> TrackInfo:
        limits = self._settings
        try:
            info = sf.info(path)
        except (OSError, RuntimeError, ValueError) as error:
            raise Rejected("not_audio", "The file is not audio or its format is not supported") from error
        if info.samplerate <= 0 or info.channels < 1 or info.frames < 0:
            raise Rejected("not_audio", "The file is not audio or its format is not supported")
        if info.frames == 0:
            raise Rejected("empty", "The file has no audio")
        if _ends_early(path):
            raise Rejected("truncated", "This WAV ends early. Export the full track and try again.")
        if info.channels > 2:
            raise Rejected("too_many_channels", "The file has more than two channels")
        if info.frames > limits.max_length_sec * info.samplerate:
            raise Rejected("too_long", f"The file is longer than {limits.max_length_sec} seconds")
        if info.frames * info.channels * DECODED_FRAME_BYTES > limits.max_decoded_bytes:
            raise Rejected("decoded_too_large", f"Decoded audio is larger than {limits.max_decoded_bytes // MB} MB")
        return TrackInfo(
            info.format, info.subtype, info.samplerate, info.channels, info.frames, info.frames / info.samplerate
        )

    def _forget(self, path: str) -> None:
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as error:
            # A download that started in time can still hold the file on Windows
            logger.warning("Will try again to remove %s: %s", path, error)
            with self._lock:
                self._orphans.append(path)


def new_id() -> str:
    """Draw an identifier that is safe in a path and hard to guess."""
    return secrets.token_urlsafe(ID_BYTES)


def _ends_early(path: str) -> bool:
    """Tell whether a RIFF/WAVE file holds fewer bytes than its own chunks promise.

    Only the header is read, chunk by chunk, so extra chunks and any header length are fine.
    Other containers are left to the library.
    """
    with open(path, "rb") as handle:
        head = handle.read(12)
        if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
            return False
        size = os.fstat(handle.fileno()).st_size
        riff = int.from_bytes(head[4:8], "little")
        if head[:4] == b"RIFF" and riff not in OPEN_SIZES and size < riff + 8:
            return True
        data_size = None
        for _ in range(MAX_CHUNKS):
            header = handle.read(8)
            if len(header) < 8:
                return False
            name, length = header[:4], int.from_bytes(header[4:8], "little")
            start = handle.tell()
            if name == b"ds64" and length >= 16:
                # RF64 keeps the real sizes of the whole file and of its data in this chunk
                body = handle.read(16)
                if len(body) == 16:
                    data_size = int.from_bytes(body[8:16], "little")
            elif name == b"data":
                length = data_size if data_size is not None else length
                if length in OPEN_SIZES:
                    return False
                if size - start < length:
                    return True
            handle.seek(start + length + (length & 1))
    return False


def _display_name(name: str | None) -> str:
    # The name is shown to the user only, the file itself is stored under a server ID
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(char for char in name if char.isprintable())[:120]


def _stem(name: str) -> str:
    stem = "".join(char for char in os.path.splitext(name)[0].strip() if char.isprintable() and char != '"')
    return stem[:80] or "track"
