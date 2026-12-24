# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Sessions, uploaded files, job folders, and how long each of them stays."""

import errno
import hashlib
import json
import logging
import os
import secrets
import shutil
import threading
import time
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import BinaryIO

import matchering as mg
import soundfile as sf

from .settings import INTERNAL_RATE, LIBRARY, MB, PREVIEW_FRAMES, Settings

logger = logging.getLogger(__name__)

ID_BYTES = 32
CHUNK = 1024 * 1024
# The library decodes every input to float64, so each channel frame takes eight bytes
DECODED_FRAME_BYTES = 8
# Headers and chunks around the audio of a WAV
WAV_HEADER = 4096
# The room that the server asks for one analyzed reference in a profile; the library writes about a tenth of it
PROFILE_BYTES = 1024 * 1024
# What one saved EQ graph takes as JSON
REPORT_BYTES = 256 * 1024
# Sizes that a writer leaves open, and the most chunks a WAV header may make the server walk
OPEN_SIZES = frozenset({0, 0xFFFFFFFF})
MAX_CHUNKS = 4096
FULL_DISK = frozenset({errno.ENOSPC, errno.EDQUOT})
PROFILE_SUFFIX = ".mgprofile"
PROFILE_FORMAT = "MGPROFILE"
PROFILE_FILE = "profile.mgprofile"
REPORT_FILE = "eq-and-limiter.json"
ARCHIVE_FILE = "masters.zip"
ARCHIVE_NAME = "Matchering masters.zip"
DISK_FULL = "Not enough disk space on the server. Free up some space and upload the file again."
NO_SPACE = "Not enough disk space on the server. Free up some space and try again."
AUDIO_EXPECTED = "This file is a profile, not a track. Send it as profile_id."
PROFILE_EXPECTED = "This file is a track, not a profile. Send it in reference_ids."
# Characters that no desktop accepts in a file name
BAD_NAME_CHARS = frozenset('\\/:*?"<>|')

OUTPUT_FILES = {
    "wav16": "master-16.wav",
    "wav24": "master-24.wav",
    "preview_target": "preview-target.wav",
    "preview_result": "preview-result.wav",
}
# Only a job that asked for a float master has the fifth WAV; the graph is written after the masters
FLOAT_FILE = {"wav32": "master-32.wav"}
GRAPH_FILE = {"report": REPORT_FILE}
DOWNLOAD_NAMES = {
    "wav16": "{} (Matchering 16-bit).wav",
    "wav24": "{} (Matchering 24-bit).wav",
    "wav32": "{} (Matchering 32-bit float).wav",
    "preview_target": "{} preview (original).wav",
    "preview_result": "{} preview (mastered).wav",
    "report": "{} (Matchering report).json",
}
# Most desktops allow 255 bytes for a file name. The longest place in the ZIP and the longest suffix take the rest.
STEM_BYTES = 255 - len("9999 - ") - max(len(name.encode()) - 2 for name in DOWNLOAD_NAMES.values())


class Rejected(Exception):
    """An upload or a job that the server does not keep, with a stable code."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class Stopped(Exception):
    """The server is closing, so what nobody can fetch anymore is left alone."""


@dataclass(frozen=True)
class TrackInfo:
    """What the header of an uploaded track says."""

    format: str
    subtype: str
    sample_rate: int
    channels: int
    frames: int
    duration: float


@dataclass(frozen=True)
class ProfileInfo:
    """What an uploaded profile says about itself."""

    sample_rate: int
    fft_size: int
    reference_count: int


@dataclass(eq=False)
class File:
    """One uploaded file that waits for a job: a track or a profile."""

    file_id: str
    path: str
    size: int
    name: str
    expires_at: float
    # Jobs that cannot let the file go yet: those that run, and those whose results can still be measured
    pins: int = field(init=False, default=0)


@dataclass(eq=False)
class Track(File):
    """An uploaded audio track."""

    meta: TrackInfo

    @property
    def decoded_bytes(self) -> int:
        return self.meta.frames * self.meta.channels * DECODED_FRAME_BYTES


@dataclass(eq=False)
class ProfileFile(File):
    """An uploaded profile that the library could read."""

    info: ProfileInfo


@dataclass(eq=False)
class Session:
    """One browser or script and everything it owns."""

    token: str
    last_seen: float
    files: dict[str, File] = field(default_factory=dict)
    jobs: dict[str, "JobFolder"] = field(default_factory=dict)


@dataclass(frozen=True)
class Output:
    """One file of a job that the client may download."""

    output_id: str
    kind: str
    path: str
    filename: str


@dataclass(frozen=True)
class Admitted:
    """The files of a job that passed every check, before anything is pinned."""

    targets: list[Track]
    references: list[Track]
    # The right side of the job when the client sent a profile instead of reference tracks
    profile: ProfileFile | None
    float32: bool

    @property
    def pair(self) -> bool:
        """Tell whether the job is one mix with one reference track, which needs no profile while it runs."""
        return len(self.targets) == 1 and len(self.references) == 1

    def files(self) -> list[File]:
        """Every input of the job, which all count against its limits."""
        return [*self.targets, *self.references, *([self.profile] if self.profile is not None else [])]


@dataclass(eq=False)
class JobFolder:
    """The working folder of one job, its inputs, and what may be downloaded from it."""

    job_id: str
    session: Session
    path: str
    inputs: list[File]
    # Inputs that Details may still need once the job is over
    kept: list[File]
    tracks: list[dict[str, Output]]
    profile: str
    archive: str
    outputs: dict[str, Output] = field(default_factory=dict)
    retired: bool = False
    expires_at: float = 0.0


def master_bytes(meta: TrackInfo, float32: bool = False) -> int:
    """Space that the masters of one mix take: the 16-bit and the 24-bit one, and the float one when it was asked for."""
    return (3 if float32 else 2) * WAV_HEADER + prepared_frames(meta) * (18 if float32 else 10)


def output_bytes(meta: TrackInfo, float32: bool = False) -> int:
    """Space that both masters, the float master when it was asked for, both previews, and the graph of one mix take."""
    frames = prepared_frames(meta)
    return master_bytes(meta, float32) + 2 * (WAV_HEADER + min(frames, PREVIEW_FRAMES) * 4) + REPORT_BYTES


def prepared_frames(meta: TrackInfo) -> int:
    """Length of a track in frames once the library has brought it to its working rate."""
    # The resampler rounds down to whole frames
    return meta.frames * INTERNAL_RATE // meta.sample_rate


class Storage:
    """Own the data directory and decide what is still there."""

    def __init__(
        self, settings: Settings, clock: Callable[[], float] = time.time, free: Callable[[str], int] | None = None
    ) -> None:
        self.clock = clock
        self.free = free or _free_bytes
        self._settings = settings
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        self._orphans: list[str] = []
        # What running uploads have claimed and not written yet, with a lock of its own
        self._claims_lock = threading.Lock()
        self._claimed = 0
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

    def lacks_room(self, needed: int) -> bool:
        """Tell whether the disk of the data directory cannot take needed more bytes."""
        return self.free(self._jobs_dir) < needed + self._settings.disk_reserve_bytes

    def add_file(self, session: Session, source: BinaryIO, name: str | None) -> File | None:
        """Copy an upload to disk, check a track by its header and a profile by its content, and keep it."""
        file_id = new_id()
        final = os.path.join(self._files_dir, file_id)
        partial = final + ".part"
        # A profile is read into memory whole before a job may use it, so it never gets near the limit of a track
        limit = self._settings.max_profile_bytes if _is_profile(name) else None
        size = 0
        try:
            with open(partial, "wb") as target:
                while chunk := source.read(CHUNK):
                    if limit is not None and size + len(chunk) > limit:
                        raise Rejected("file_too_large", f"The profile exceeds {shown(limit)}.", 413)
                    if not self._claim(len(chunk)):
                        raise Rejected("not_enough_space", DISK_FULL, 507)
                    try:
                        target.write(chunk)
                    finally:
                        # The piece is on the disk now, or lost: it is no longer only claimed
                        self._unclaim(len(chunk))
                    size += len(chunk)
            checked: TrackInfo | ProfileInfo = (
                self._read_profile(partial) if limit is not None else self._inspect(partial)
            )
            os.replace(partial, final)
        except OSError as error:
            self._forget(partial)
            # Another upload or another program may have used the room that the claim still saw
            if error.errno not in FULL_DISK:
                raise
            raise Rejected("not_enough_space", DISK_FULL, 507) from error
        except BaseException:
            self._forget(partial)
            raise
        now = self.clock()
        expires_at = now + self._settings.ttl_sec
        display = _display_name(name)
        file = (
            ProfileFile(file_id, final, size, display, expires_at, checked)
            if isinstance(checked, ProfileInfo)
            else Track(file_id, final, size, display, expires_at, checked)
        )
        with self._lock:
            known = self._sessions.get(session.token) is session and self._alive(session, now)
            if known:
                session.files[file_id] = file
        if not known:
            # The session ended while the upload was still arriving
            self._forget(final)
            return None
        return file

    def _claim(self, size: int) -> bool:
        """Reserve room for the next piece of an upload; tell whether the disk can take it.

        What running uploads have claimed and not written yet is not on the disk yet, so it is counted
        as taken: two uploads at once cannot both spend the same free bytes, and none of them eats
        into the reserve of the disk. The check and the claim share one short lock of their own.
        """
        with self._claims_lock:
            if self.lacks_room(self._claimed + size):
                return False
            self._claimed += size
            return True

    def _unclaim(self, size: int) -> None:
        with self._claims_lock:
            self._claimed -= size

    def available(self, session: Session, file_ids: list[str]) -> list[str]:
        """Check reuse without pinning the files or extending their lifetime."""
        with self._lock:
            now = self.clock()
            return [fid for fid in file_ids if (file := session.files.get(fid)) is not None and now < file.expires_at]

    def admit(
        self,
        session: Session,
        target_ids: Sequence[str],
        reference_ids: Sequence[str],
        profile_id: str | None,
        float32: bool,
    ) -> Admitted | None:
        """Check a whole job before anything is pinned: return its files, or None.

        None means that a file is unknown or expired. Raise Rejected for a file in the wrong place,
        and for what the server cannot take.
        """
        limits = self._settings
        if len(target_ids) + len(reference_ids) + (profile_id is not None) > limits.max_files:
            raise Rejected(
                "too_many_files",
                f"A job can include up to {limits.max_files} files, counting both mixes and references.",
            )
        found: list[list[File]] = []
        with self._lock:
            now = self.clock()
            for ids in (target_ids, reference_ids):
                group: list[File] = []
                found.append(group)
                for file_id in ids:
                    file = session.files.get(file_id)
                    if file is None or now >= file.expires_at:
                        return None
                    group.append(file)
            profile = session.files.get(profile_id) if profile_id is not None else None
            if profile_id is not None and (profile is None or now >= profile.expires_at):
                return None
        # Every file exists, but one may sit on the wrong side: a profile among the tracks, or a track as the profile
        tracks = _only_tracks(*found)
        targets, references = tracks[: len(target_ids)], tracks[len(target_ids) :]
        if profile is not None and not isinstance(profile, ProfileFile):
            raise Rejected("profile_expected", PROFILE_EXPECTED)
        imported = profile if isinstance(profile, ProfileFile) else None
        files: list[File] = [*tracks, *([imported] if imported is not None else [])]
        if sum(file.size for file in files) > limits.max_total_bytes:
            raise Rejected("album_too_large", f"The combined file size exceeds {limits.max_total_bytes // MB} MiB.")
        if sum(track.decoded_bytes for track in tracks) > limits.max_total_decoded_bytes:
            raise Rejected(
                "decoded_too_large",
                f"The decoded audio exceeds {limits.max_total_decoded_bytes // MB} MiB in total.",
            )
        # The profile of the references, the files and the graph of every mix, and a ZIP with every master
        needed = len(references) * PROFILE_BYTES + sum(output_bytes(track.meta, float32) for track in targets)
        if len(targets) > 1:
            needed += sum(master_bytes(track.meta, float32) for track in targets)
        if self.lacks_room(needed):
            # The reserve is included: who frees exactly this much has enough the next time
            wanted = needed + limits.disk_reserve_bytes
            raise Rejected(
                "not_enough_space",
                f"Not enough disk space on the server. This job needs {(wanted + MB - 1) // MB} MiB free, "
                "reserve included. Free up some space and try again.",
                507,
            )
        return Admitted(targets, references, imported, float32)

    def create_job(self, session: Session, files: Admitted) -> JobFolder | None:
        """Make an empty job folder and protect its inputs until the job ends."""
        job_id = new_id()
        folder = os.path.join(self._jobs_dir, job_id)
        inputs = files.files()
        # Every track may be needed by Details once the job is over; retire keeps only the part that is wanted
        kept: list[File] = [*files.targets, *files.references]
        created = False
        try:
            os.mkdir(folder)
            created = True
            tracks = self._tracks(folder, files.targets, files.float32)
        except OSError as error:
            if created:
                self._forget(folder)
            if error.errno in FULL_DISK:
                raise Rejected("not_enough_space", NO_SPACE, 507) from error
            raise
        record = JobFolder(
            job_id=job_id,
            session=session,
            path=folder,
            inputs=inputs,
            kept=kept,
            tracks=tracks,
            profile=os.path.join(folder, PROFILE_FILE),
            archive=os.path.join(folder, ARCHIVE_FILE),
        )
        with self._lock:
            now = self.clock()
            ready = self._sessions.get(session.token) is session and self._alive(session, now)
            ready = ready and all(
                session.files.get(file.file_id) is file and now < file.expires_at for file in record.inputs
            )
            if ready:
                for file in record.inputs:
                    file.pins += 1
                    file.expires_at = now + self._settings.ttl_sec
                session.jobs[job_id] = record
        if not ready:
            self._forget(folder)
            return None
        return record

    @staticmethod
    def _tracks(folder: str, targets: Sequence[Track], float32: bool) -> list[dict[str, Output]]:
        """Make a folder for every mix and name its files; the folder name is the place in the request."""
        width = max(2, len(str(len(targets))))
        files = {**OUTPUT_FILES, **(FLOAT_FILE if float32 else {}), **GRAPH_FILE}
        tracks = []
        for number, target in enumerate(targets, start=1):
            path = os.path.join(folder, f"{number:0{width}d}")
            os.mkdir(path)
            stem = _stem(target.name)
            tracks.append(
                {
                    kind: Output(new_id(), kind, os.path.join(path, file_name), DOWNLOAD_NAMES[kind].format(stem))
                    for kind, file_name in files.items()
                }
            )
        return tracks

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

    def retire(self, folder: JobFolder, keep: bool, wanted: Sequence[File] = ()) -> bool:
        """End a job: start its retrieval period and release its inputs, once.

        Of the inputs that Details may need, only the wanted ones stay protected until the results expire,
        even past their own time: the mixes that finished, and the reference of a finished single pair.
        Call it before the final state is published. Return whether the folder should be wiped.
        """
        with self._lock:
            if folder.retired:
                return False
            folder.retired = True
            folder.expires_at = self.clock() + self._settings.ttl_sec
            for file in folder.inputs:
                file.pins -= 1
            # A mix without a master cannot be measured, and a job that keeps nothing wants nothing
            folder.kept = [file for file in folder.kept if file in wanted]
            for file in folder.kept:
                file.pins += 1
        return not keep

    def _release(self, folder: JobFolder) -> None:
        """Let go of the inputs that a job kept for Details. Call with the lock held, once per job."""
        for file in folder.kept:
            file.pins -= 1
        folder.kept = []

    def wipe(self, folder: JobFolder) -> None:
        """Remove the folder of a job that has nothing to download."""
        self._forget(folder.path)

    def publish(self, folder: JobFolder, outputs: dict[str, Output]) -> None:
        """List finished files for download: call it before their track or job shows as finished."""
        with self._lock:
            folder.outputs.update({output.output_id: output for output in outputs.values()})

    def open_output(self, folder: JobFolder, output_id: str) -> tuple[BinaryIO, Output]:
        """Open a finished output, or raise KeyError when there is none or it is gone.

        Only published files are known here, so a track that is still being written stays out.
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

    def discard(self, paths: Iterable[str]) -> None:
        """Remove outputs that a track did not finish."""
        for path in paths:
            self._forget(path)

    def pack(self, folder: JobFolder, entries: Sequence[tuple[str, str]], stopping: Callable[[], bool]) -> Output:
        """Collect finished masters into one ZIP on disk, read and written in pieces."""
        partial = folder.archive + ".part"
        try:
            with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                for name, path in entries:
                    entry = zipfile.ZipInfo.from_file(path, name)
                    with open(path, "rb") as source, archive.open(entry, "w") as target:
                        while chunk := source.read(CHUNK):
                            if stopping():
                                raise Stopped
                            target.write(chunk)
            os.replace(partial, folder.archive)
        except BaseException:
            self._forget(partial)
            raise
        return Output(new_id(), "zip", folder.archive, ARCHIVE_NAME)

    def cleanup(self) -> None:
        """Remove expired uploads, job folders, and sessions that have nothing left."""
        doomed: list[str] = []
        with self._lock:
            if self._orphans:
                doomed, self._orphans = self._orphans, []
            now = self.clock()
            for session in list(self._sessions.values()):
                dead = not self._alive(session, now)
                # The jobs go first: an input that one of them kept for Details may be due right after
                for job_id, job_folder in list(session.jobs.items()):
                    if job_folder.retired and (dead or job_folder.expires_at <= now):
                        del session.jobs[job_id]
                        doomed.append(job_folder.path)
                        self._release(job_folder)
                for file_id, file in list(session.files.items()):
                    if not file.pins and (dead or file.expires_at <= now):
                        del session.files[file_id]
                        doomed.append(file.path)
                if dead and not session.jobs:
                    del self._sessions[session.token]
        for path in doomed:
            self._forget(path)

    def _read_profile(self, path: str) -> ProfileInfo:
        """Check an uploaded profile the way the library reads it, before any job gets to use it."""
        limits = self._settings
        try:
            profile = mg.Profile.load(path)
            profile.validate(LIBRARY)
        except mg.ModuleError as error:
            raise Rejected(str(error.code), error.message) from error
        if len(profile.analyses) > limits.max_profile_references:
            raise Rejected(
                "too_many_references",
                f"A profile can hold up to {limits.max_profile_references} references on this server.",
            )
        return ProfileInfo(profile.internal_sample_rate, profile.fft_size, len(profile.analyses))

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
            raise Rejected("decoded_too_large", f"The decoded audio exceeds {limits.max_decoded_bytes // MB} MiB.")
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


def whole(path: str) -> bool:
    """Tell whether a written WAV holds exactly the bytes that its header promises.

    A writer that ran out of disk space can leave a file that opens well and ends early.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(12)
            size = os.fstat(handle.fileno()).st_size
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return False
            if int.from_bytes(head[4:8], "little") != size - 8:
                return False
            position = 12
            while position + 8 <= size:
                handle.seek(position)
                header = handle.read(8)
                length = int.from_bytes(header[4:8], "little")
                if header[:4] == b"data":
                    return length not in OPEN_SIZES and position + 8 + length <= size
                position += 8 + length + (length & 1)
    except OSError:
        pass
    return False


def whole_json(path: str) -> bool:
    """Tell whether a written JSON file holds one whole document.

    The check of a WAV is for RIFF chunks. Here a writer on a full disk leaves a file that ends early.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            return isinstance(json.load(handle), dict)
    except (OSError, ValueError):
        return False


def library_text(code: int) -> str:
    """The text that the library sends with one of its error codes."""
    return mg.ModuleError(mg.Code(code)).message


def _only_tracks(*groups: Sequence[File]) -> list[Track]:
    """The files as tracks, or Rejected for the first one that is a profile."""
    tracks = []
    for group in groups:
        for file in group:
            if not isinstance(file, Track):
                raise Rejected("audio_expected", AUDIO_EXPECTED)
            tracks.append(file)
    return tracks


def _is_profile(name: str | None) -> bool:
    # The name decides what a file is, as with audio: the server stores it under an ID of its own
    return (name or "").lower().endswith(PROFILE_SUFFIX)


def shown(limit: int) -> str:
    """A limit of bytes in whole MiB, or in whole KiB when it is smaller than one MiB."""
    if limit % MB == 0:
        return f"{limit // MB} MiB"
    return f"{limit // 1024} KiB"


def new_id() -> str:
    """Draw an identifier that is safe in a path and hard to guess."""
    return secrets.token_urlsafe(ID_BYTES)


def profile_output(path: str, references: Sequence[Track]) -> Output | None:
    """Check a generated profile and name its download after the first reference."""
    stem = _stem(references[0].name)
    try:
        mg.Profile.load(path)
        if len(references) > 1:
            with open(path, "rb") as stream:
                tag = hashlib.file_digest(stream, "sha256").hexdigest()[:6]
            stem += f" + {len(references) - 1} more [{tag}]"
    except (mg.ModuleError, OSError):
        return None
    return Output(new_id(), "profile", path, stem + PROFILE_SUFFIX)


def _free_bytes(path: str) -> int:
    return shutil.disk_usage(path).free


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
    # The stem ends up in download headers and in the names inside the ZIP
    stem = "".join(char for char in os.path.splitext(name)[0] if char.isprintable() and char not in BAD_NAME_CHARS)
    stem = stem[:80]
    # Whole characters go until the name fits its bytes: a desktop counts bytes, not characters
    while len(stem.encode("utf-8")) > STEM_BYTES:
        stem = stem[:-1]
    return stem.strip(" .") or "track"
