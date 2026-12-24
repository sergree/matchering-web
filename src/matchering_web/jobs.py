# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""One queue for all sessions, with one temporary worker process at a time."""

import logging
import multiprocessing
import queue
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from multiprocessing.connection import wait
from multiprocessing.process import BaseProcess
from typing import TYPE_CHECKING

import matchering as mg

from .storage import (
    NO_SPACE,
    PROFILE_BYTES,
    File,
    JobFolder,
    Output,
    ProfileFile,
    Session,
    Stopped,
    Storage,
    Track,
    master_bytes,
    output_bytes,
    prepared_frames,
    profile_output,
    whole,
    whole_json,
)
from .worker import Analysis, Measurement, Task, analyze, master, measure, serve

if TYPE_CHECKING:
    from .worker import PipeEnd

logger = logging.getLogger(__name__)

SWEEP_INTERVAL = 10.0
STOP_TIMEOUT = 10.0
# Time for a worker that has closed its pipe to leave on its own
EXIT_TIMEOUT = 10.0
INTERRUPTED = "Processing was interrupted. Try again."
INTERRUPTED_DETAILS = "The measurements were interrupted."
FAILED_DETAILS = "The measurements could not be completed."
NO_ARCHIVE = "Could not create the ZIP archive. Download the WAV files individually."
NO_ARCHIVE_DISK = "Not enough disk space for a ZIP archive. Download the WAV files individually."
NO_GRAPH = "The EQ graph of this mix could not be saved."
NO_PROFILE = "The reference profile could not be saved."
NO_PROFILE_ROOM = "Not enough disk space on the server to save the reference profile."
NO_BEFORE = "The loudness of the mix before mastering could not be measured."
NO_AFTER = "The loudness of the master could not be measured."
# What the server logs for a part that the measuring process could not deliver
FAILED_DETAILS_PARTS = {
    "profile": "the reference profile could not be saved",
    "before": "the mix could not be measured",
    "after": "the master could not be measured",
}
MASTERS = ("wav16", "wav24")


class State(StrEnum):
    """Where a job, or one mix of it, is."""

    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    DONE = "done"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobStage(StrEnum):
    """The part of a job that the server is in."""

    ANALYZING = "analyzing"
    MASTERING = "mastering"
    PACKAGING = "packaging"


class Stage(StrEnum):
    """The part of mastering that the library has started."""

    LOADING = "loading"
    MATCHING_LEVELS = "matching_levels"
    MATCHING_EQ = "matching_eq"
    CORRECTING_LEVELS = "correcting_levels"
    FINALIZING = "finalizing"
    EXPORTING = "exporting"
    MAKING_PREVIEWS = "making_previews"


# Each of these library messages opens a new stage
STAGES: dict[int, Stage] = {
    mg.Code.INFO_LOADING: Stage.LOADING,
    mg.Code.INFO_MATCHING_LEVELS: Stage.MATCHING_LEVELS,
    mg.Code.INFO_MATCHING_FREQS: Stage.MATCHING_EQ,
    mg.Code.INFO_CORRECTING_LEVELS: Stage.CORRECTING_LEVELS,
    mg.Code.INFO_FINALIZING: Stage.FINALIZING,
    mg.Code.INFO_EXPORTING: Stage.EXPORTING,
    mg.Code.INFO_MAKING_PREVIEWS: Stage.MAKING_PREVIEWS,
}
FINISHED = frozenset({State.DONE, State.PARTIAL, State.FAILED, State.CANCELLED})
ACTIVE = frozenset({State.RUNNING, State.CANCELLING})
# The states in which a mix, or the worker of one step, cannot change anymore
SETTLED = frozenset({State.DONE, State.FAILED, State.CANCELLED})


class Conflict(Exception):
    """An idempotency key that the session already used for a different request."""


class Unknown(Exception):
    """A mix that is not part of the job."""


class NotReady(Exception):
    """A mix of the job that has no master to look at."""


class Gone(Exception):
    """A job that ran out of time on the way from the route to the queue."""


@dataclass(frozen=True)
class Failure:
    """Why a mix or a whole job has no master, or why a job has no ZIP."""

    code: int | None
    message: str
    reference: File | None = None


@dataclass(frozen=True)
class Mastering:
    """The settings that every mix of a job is mastered with."""

    eq_strength: float = 1.0
    dither: bool = True
    float32: bool = False


@dataclass(eq=False)
class Item:
    """One mix of a job and what the server knows about its progress."""

    target: Track
    files: dict[str, Output]
    state: State = State.QUEUED
    stage: Stage | None = None
    error: Failure | None = None
    reported: str | None = None
    code: int | None = None
    text: str | None = None
    # Why the graph of this mix is missing, in the words of the worker
    unreported: str | None = None
    details: "Details | None" = None
    warnings: set[int] = field(default_factory=set)

    def log(self, kind: str, message: str) -> None:
        """Keep the current stage and one copy of each warning, even if the mix was read twice."""
        prefix, separator, _ = message.partition(": ")
        if not separator or len(prefix) != 4 or not prefix.isdecimal():
            return
        code = int(prefix)
        if kind == "stage":
            self.stage = STAGES.get(code, self.stage)
        elif 3000 <= code < 4000:
            self.warnings.add(code)


@dataclass(eq=False)
class Details:
    """The request to measure one finished mix, and how far it is."""

    job: "Job"
    item: Item
    state: State = State.QUEUED
    before: dict[str, float | None] | None = None
    after: dict[str, float | None] | None = None
    error: str | None = None
    reported: str | None = None
    code: int | None = None
    text: str | None = None
    # What the measuring process sent, before the server made sense of it
    outcome: dict[str, object] | None = None


@dataclass(eq=False)
class Job:
    """One mastering request and what the server knows about its progress."""

    job_id: str
    folder: JobFolder
    key: str
    targets: list[Track]
    references: list[Track]
    # The profile that the client sent instead of reference tracks
    imported: ProfileFile | None
    settings: Mastering
    items: list[Item]
    # Whether the references are analyzed into one profile before the first mix
    shared: bool
    state: State = State.QUEUED
    stage: JobStage = JobStage.MASTERING
    reference: Track | None = None
    error: Failure | None = None
    # Why there is no ZIP. It is told to the client, but it never decides the state of the job.
    archive_error: Failure | None = None
    archive: Output | None = None
    pending_profile: Output | None = None
    # The profile that the server gives out: the shared one, or the one that Details made
    exported: Output | None = None
    reported: str | None = None
    code: int | None = None
    text: str | None = None
    cancel_requested: bool = False
    process: BaseProcess | None = None

    @property
    def request(self) -> tuple[tuple[str, ...], tuple[str, ...], str | None, Mastering]:
        """What a retry has to repeat to be the same request: the files in their order, and the settings."""
        return (
            tuple(file.file_id for file in self.targets),
            tuple(file.file_id for file in self.references),
            self.imported.file_id if self.imported is not None else None,
            self.settings,
        )


class JobManager:
    """Queue the jobs of all sessions and run them one after another."""

    def __init__(
        self,
        storage: Storage,
        link_base: str,
        worker: Callable[[Task, "PipeEnd"], None] = master,
        analyzer: Callable[[Analysis, "PipeEnd"], None] = analyze,
        measurer: Callable[[Measurement, "PipeEnd"], None] = measure,
    ) -> None:
        self.worker = worker
        self.analyzer = analyzer
        self.measurer = measurer
        self._storage = storage
        self._link_base = link_base
        self._lock = threading.Lock()
        # Jobs and requests for Details wait here together, so one heavy process runs at a time
        self._queue: queue.SimpleQueue[Job | Details | None] = queue.SimpleQueue()
        self._jobs: dict[str, Job] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._thread: threading.Thread | None = None
        self._process: BaseProcess | None = None
        self._closing = False

    def start(self) -> None:
        thread = threading.Thread(target=self._serve, name="matchering-web-jobs", daemon=True)
        thread.start()
        self._thread = thread

    def stop(self) -> None:
        """Stop the queue and leave no worker process behind."""
        wipes: list[JobFolder] = []
        with self._lock:
            self._closing = True
            for job in self._jobs.values():
                if job.state in FINISHED:
                    continue
                job.cancel_requested = True
                if job.state is State.QUEUED:
                    # Decided under the lock, so the queue never starts this job
                    job.state = State.CANCELLED
                    for item in job.items:
                        item.state = State.CANCELLED
                    if self._storage.retire(job.folder, keep=False):
                        wipes.append(job.folder)
            self._queue.put(None)
            process = self._process
        _terminate(process)
        for folder in wipes:
            self._storage.wipe(folder)
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=STOP_TIMEOUT)
            if thread.is_alive():
                logger.error("The job queue did not stop in time")

    def __len__(self) -> int:
        """Count the jobs that are still known, finished ones included."""
        with self._lock:
            return len(self._jobs)

    @property
    def process(self) -> BaseProcess | None:
        """The worker process of the step that runs now."""
        return self._process

    def submit(
        self,
        session: Session,
        target_ids: Sequence[str],
        reference_ids: Sequence[str],
        key: str,
        profile_id: str | None = None,
        settings: Mastering | None = None,
    ) -> Job | None:
        """Add a job, or return the one that the session started earlier with the same key.

        Return None when a file is unknown or expired. Raise Conflict when the session used the
        key for another request. What the server cannot take raises Rejected, before anything is pinned.
        """
        # The defaults are put in now, so that a request without settings equals one that spells them out
        mastering = settings if settings is not None else Mastering()
        wanted = (tuple(target_ids), tuple(reference_ids), profile_id, mastering)
        with self._lock:
            known = self._keys.get((session.token, key))
            if known is not None:
                job = self._jobs[known]
                if self._storage.ready(job.folder):
                    if job.request != wanted:
                        raise Conflict(key)
                    return job
                # The storage period of that job is over, so its key is free again
                del self._keys[(session.token, key)]
            files = self._storage.admit(session, target_ids, reference_ids, profile_id, mastering.float32)
            if files is None:
                return None
            folder = self._storage.create_job(session, files)
            if folder is None:
                return None
            job = Job(
                job_id=folder.job_id,
                folder=folder,
                key=key,
                targets=files.targets,
                references=files.references,
                imported=files.profile,
                settings=mastering,
                items=[Item(target, track) for target, track in zip(files.targets, folder.tracks, strict=True)],
                # References of audio are analyzed into one profile before the first mix, unless it is a single pair.
                # A profile that the client uploaded needs no analysis at all.
                shared=bool(files.references) and not files.pair,
            )
            self._jobs[job.job_id] = job
            self._keys[(session.token, key)] = job.job_id
        self._queue.put(job)
        return job

    def details(self, job: Job, target_id: str) -> tuple[dict[str, object], State]:
        """Start the measurements of one finished mix, or tell how far they are.

        Return the job the way the API shows it, and the state of the request. Both are taken under the same
        lock as the queueing, so the code of the answer and its body always tell of one state of the request.
        Raise Unknown for a mix that is not part of the job and NotReady for one without a master.
        A request is made once per mix: whoever asks again, from a second tab or after a lost answer,
        shares its state and its result.
        """
        with self._lock:
            if not self._storage.ready(job.folder):
                raise Gone(job.job_id)
            item = next((item for item in job.items if item.target.file_id == target_id), None)
            if item is None:
                raise Unknown(target_id)
            if item.state is not State.DONE:
                raise NotReady(target_id)
            if item.details is None:
                item.details = Details(job, item)
                self._queue.put(item.details)
            return self._describe(job), item.details.state

    def cancel(self, job: Job) -> None:
        """Remove a queued job or stop a running one; whatever is finished stays as it is."""
        wipe = False
        process = None
        with self._lock:
            if all(item.state in SETTLED for item in job.items):
                # The job is over, or only its archive is being written: a late cancel changes nothing
                return
            job.cancel_requested = True
            if job.state is State.QUEUED:
                # Decided under the lock, so the queue never starts this job
                job.state = State.CANCELLED
                for item in job.items:
                    item.state = State.CANCELLED
                wipe = self._storage.retire(job.folder, keep=False)
            else:
                job.state = State.CANCELLING
                process = job.process
        _terminate(process)
        if wipe:
            self._storage.wipe(job.folder)

    def lookup(self, session: Session, job_id: str) -> Job | None:
        """Find a job of the session that is still within its retrieval period."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.folder.session is not session or not self._storage.ready(job.folder):
                return None
            return job

    def status(self, job: Job) -> dict[str, object]:
        """Describe a job the way the API returns it."""
        with self._lock:
            return self._describe(job)

    def _describe(self, job: Job) -> dict[str, object]:
        """Call with the lock held: describe a job the way the API returns it."""
        state = job.state
        items: list[dict[str, object]] = []
        for item in job.items:
            entry: dict[str, object] = {"target_id": item.target.file_id, "state": item.state}
            if item.stage is not None and item.state is State.RUNNING:
                entry["stage"] = item.stage
            if item.error is not None:
                entry["error"] = {"code": item.error.code, "message": item.error.message}
            if item.state is State.DONE:
                if item.warnings:
                    entry["warnings"] = sorted(item.warnings)
                for output in item.files.values():
                    entry[output.kind] = f"{self._link_base}/{job.job_id}/files/{output.output_id}"
            if item.details is not None:
                entry["details"] = _shown(item.details)
            items.append(entry)
        result: dict[str, object] = {
            "job_id": job.job_id,
            "state": state,
            "settings": asdict(job.settings),
            "items": items,
        }
        if state in ACTIVE:
            result["stage"] = job.stage
            if job.stage is JobStage.ANALYZING:
                result["reference_count"] = len(job.references)
                if job.reference is not None:
                    result["reference_index"] = job.references.index(job.reference) + 1
                    result["reference_id"] = job.reference.file_id
        # The reason why the job stopped comes first; a missing archive is only noted
        failure = job.error or job.archive_error
        if failure is not None:
            error: dict[str, object] = {"code": failure.code, "message": failure.message}
            if failure.reference is not None:
                error["reference_id"] = failure.reference.file_id
            result["error"] = error
        if job.archive is not None:
            result["zip"] = f"{self._link_base}/{job.job_id}/files/{job.archive.output_id}"
        if job.exported is not None:
            result["profile"] = f"{self._link_base}/{job.job_id}/files/{job.exported.output_id}"
        if job.folder.retired:
            result["expires_at"] = datetime.fromtimestamp(job.folder.expires_at, UTC)
        return result

    def sweep(self) -> None:
        """Remove expired files and forget the jobs that pointed to them."""
        self._storage.cleanup()
        with self._lock:
            for job_id, job in list(self._jobs.items()):
                if self._storage.knows(job.folder):
                    continue
                del self._jobs[job_id]
                key = (job.folder.session.token, job.key)
                # The session may have given the same key to a newer job
                if self._keys.get(key) == job_id:
                    del self._keys[key]

    def _serve(self) -> None:
        while True:
            try:
                work = self._queue.get(timeout=SWEEP_INTERVAL)
            except queue.Empty:
                self._clean()
                continue
            if work is None:
                return
            try:
                if isinstance(work, Details):
                    self._measure(work)
                else:
                    self._run(work)
            except Exception:
                if isinstance(work, Details):
                    # The mastering of that job is over: whatever broke here concerns its request and nothing else
                    logger.exception(
                        "Job %s: the measurements of mix %s could not run", work.job.job_id, work.item.target.file_id
                    )
                    self._fail(work)
                else:
                    logger.exception("Job %s could not run", work.job_id)
                    self._abandon(work)
            # Also between jobs: a busy queue must not hold the cleanup for hours
            self._clean()

    def _clean(self) -> None:
        try:
            self.sweep()
        except Exception:
            logger.exception("Cleanup failed, will retry")

    def _run(self, job: Job) -> None:
        with self._lock:
            if job.state is State.CANCELLED:
                return
            job.state = State.RUNNING
        try:
            if job.shared:
                self._analyze(job)
            # It checks by itself whether the analysis left anything to do
            self._master_all(job)
        except Exception:
            logger.exception("Job %s could not run", job.job_id)
            self._abandon(job)
        self._conclude(job)

    def _analyze(self, job: Job) -> None:
        """Prepare the profile that every mix of the job uses, or end the job right here."""
        what = f"Job {job.job_id}"
        count = len(job.references)
        with self._lock:
            job.stage = JobStage.ANALYZING
        if self._stopped(job) or self._out_of_room(job, PROFILE_BYTES * count):
            return
        task = Analysis(tuple(file.path for file in job.references), job.folder.profile)
        receiver, process = self._start(self.analyzer, task, job)
        try:
            self._listen(receiver, process, lambda: self._feed(job, receiver))
        finally:
            receiver.close()
        process.join()
        exitcode = process.exitcode
        prepared = profile_output(task.profile, job.references) if exitcode == 0 and job.reported == "done" else None
        with self._lock:
            job.process = self._process = None
            if prepared is not None:
                job.pending_profile = prepared
                logger.info(
                    "%s: the profile of %d %s is ready", what, count, "reference" if count == 1 else "references"
                )
                return
            if exitcode == 0 and job.reported == "error" and job.code is not None:
                # No mix is mastered with less than every reference
                job.error = Failure(job.code, job.text or INTERRUPTED, job.reference)
            elif not job.cancel_requested:
                job.error = Failure(None, NO_SPACE if self._storage.lacks_room(0) else INTERRUPTED)
        if job.error is not None:
            self._log(what, job, State.FAILED, job.error, exitcode)

    def _master_all(self, job: Job) -> None:
        with self._lock:
            job.stage = JobStage.MASTERING
        for number, item in enumerate(job.items, start=1):
            if self._stopped(job) or self._out_of_room(job, output_bytes(item.target.meta, job.settings.float32)):
                break
            self._master(job, item, number)
        self._pack(job)

    def _master(self, job: Job, item: Item, number: int) -> None:
        """Master one mix in a process of its own and settle what came out of it."""
        files = item.files
        with self._lock:
            item.state = State.RUNNING
        frames = prepared_frames(item.target.meta)
        task = Task(
            target=item.target.path,
            reference=job.references[0].path if job.references else None,
            # The profile of a job is the one the client uploaded, or the one shared by several references
            profile=job.imported.path if job.imported is not None else (job.folder.profile if job.shared else None),
            # A profile keeps no samples, so a mix as long as a reference needs a closer look
            candidates=(
                tuple(file.path for file in job.references if prepared_frames(file.meta) == frames)
                if job.shared
                else ()
            ),
            wav16=files["wav16"].path,
            wav24=files["wav24"].path,
            preview_target=files["preview_target"].path,
            preview_result=files["preview_result"].path,
            wav32=files["wav32"].path if "wav32" in files else None,
            report=files["report"].path,
            eq_strength=job.settings.eq_strength,
            dither=job.settings.dither,
        )
        receiver, process = self._start(self.worker, task, job)
        try:
            self._listen(receiver, process, lambda: self._feed(item, receiver))
        finally:
            receiver.close()
        process.join()
        self._settle(job, item, number, process.exitcode)

    def _settle(self, job: Job, item: Item, number: int, exitcode: int | None) -> None:
        """Turn the last message of a worker and its exit code into the state of its mix."""
        leftover: list[str] = []
        with self._lock:
            job.process = self._process = None
            graph = item.files.get("report")
            if graph is not None and not whole_json(graph.path):
                # The masters stand or fall on their own: a graph that is not whole only costs its link
                del item.files["report"]
                leftover.append(graph.path)
            if exitcode == 0 and item.reported == "done" and _complete(item):
                # Listed before the state says done, so a link never comes ahead of its file
                self._storage.publish(job.folder, item.files)
                if job.pending_profile is not None:
                    # The first finished mix shows that the shared profile works
                    self._storage.publish(job.folder, {"profile": job.pending_profile})
                    job.exported, job.pending_profile = job.pending_profile, None
                state, failure = State.DONE, None
            elif exitcode == 0 and item.reported == "error" and item.code is not None:
                state, failure = State.FAILED, Failure(item.code, item.text or INTERRUPTED)
            elif job.cancel_requested:
                # The stop came from the client, whatever the worker had reached by then
                state, failure = State.CANCELLED, None
            else:
                # Say that the disk is full only when it really is: the worker itself cannot tell
                full = self._storage.lacks_room(0)
                state, failure = State.FAILED, Failure(None, NO_SPACE if full else INTERRUPTED)
                if full:
                    # The disk ran out under this mix, so the next one would hit the same. The reason is
                    # fixed now: once the files of this mix are gone, the room seems to be back.
                    job.error = job.error or failure
                    logger.error("Job %s stopped: the disk of the server is full", job.job_id)
            item.state, item.error = state, failure
            if state is not State.DONE:
                leftover.extend(output.path for output in item.files.values())
        self._storage.discard(leftover)
        self._log(f"Job {job.job_id}, mix {number}", item, state, failure, exitcode)
        if item.unreported is not None:
            logger.error("Job %s, mix %d: the EQ graph could not be saved\n%s", job.job_id, number, item.unreported)

    def _pack(self, job: Job) -> None:
        """Put every master of every finished mix into one ZIP, for a job with several mixes.

        Whatever goes wrong here costs the archive and nothing else: the masters stay where they are.
        """
        done = [(number, item) for number, item in enumerate(job.items, start=1) if item.state is State.DONE]
        with self._lock:
            if self._closing or len(job.items) < 2 or not done:
                return
            job.stage = JobStage.PACKAGING
        width = max(2, len(str(len(job.items))))
        float32 = job.settings.float32
        kinds = (*MASTERS, "wav32") if float32 else MASTERS
        entries = [
            (f"{number:0{width}d} - {item.files[kind].filename}", item.files[kind].path)
            for number, item in done
            for kind in kinds
        ]
        no_room = self._no_room(sum(master_bytes(item.target.meta, float32) for _, item in done))
        if no_room is not False:
            self._no_archive(job, Failure(None, NO_ARCHIVE_DISK if no_room else NO_ARCHIVE))
            return
        try:
            # A cancel by the client came before this point; only the server closing stops the archive now
            archive = self._storage.pack(job.folder, entries, lambda: self._closing)
        except Stopped:
            return
        except OSError:
            logger.exception("Job %s: the ZIP archive could not be written", job.job_id)
            self._no_archive(job, Failure(None, NO_ARCHIVE_DISK if self._no_room(0) else NO_ARCHIVE))
            return
        with self._lock:
            job.archive = archive
            self._storage.publish(job.folder, {"zip": archive})

    def _conclude(self, job: Job) -> None:
        """Give the job and every mix a final state, then start the retrieval period."""
        leftover: list[str] = []
        with self._lock:
            for item in job.items:
                if item.state in SETTLED:
                    continue
                if item.state is State.RUNNING:
                    # Only an error of the server itself stops a mix without settling it
                    leftover.extend(output.path for output in item.files.values())
                item.state = State.CANCELLED
            if all(item.state is State.DONE for item in job.items):
                state = State.DONE
            elif job.error is None and any(item.state is State.CANCELLED for item in job.items):
                state = State.CANCELLED
            elif any(item.state is State.DONE for item in job.items):
                state = State.PARTIAL
            else:
                state = State.FAILED
            wipe = self._finish(job, state)
        self._storage.discard(leftover)
        # Why a job failed is logged where it happened, once, with the real exit code or traceback
        logger.info("Job %s is %s", job.job_id, state.value)
        if wipe:
            self._storage.wipe(job.folder)

    def _measure(self, request: Details) -> None:
        """Measure one finished mix in a process of its own. The job it belongs to stays as it is.

        Whatever goes wrong here ends the request and nothing else. The mastering of that job is over, so
        nothing of it is changed, whatever the server learns about the disk on the way.
        """
        job, item = request.job, request.item
        what = f"Job {job.job_id}, mix {item.target.file_id}"
        task = Measurement(item.target.path, item.files["wav24"].path)
        with self._lock:
            if self._closing or item.details is not request or not self._storage.ready(job.folder):
                # The job ran out of time while its request waited in the queue
                return
            request.state = State.RUNNING
            if job.exported is None and not job.shared and job.references:
                # Only a single pair from audio has no profile yet
                task = replace(task, reference=job.references[0].path, profile=job.folder.profile)
        # False when the profile was tried, True when the disk is full, None when that could not be found out
        no_room: bool | None = False
        if task.reference is not None:
            no_room = self._no_room(PROFILE_BYTES)
            if no_room is not False:
                # The loudness does not depend on the profile, so it is measured all the same
                task = replace(task, reference=None, profile=None)
        try:
            receiver, process = self._start(self.measurer, task, job)
            try:
                self._listen(receiver, process, lambda: self._feed(request, receiver))
            finally:
                receiver.close()
            process.join()
        except Exception:
            logger.exception("%s: the measurements could not run", what)
            self._stop_process(job)
            self._settle_details(request, no_room, None)
            return
        self._settle_details(request, no_room, process.exitcode)

    def _no_room(self, needed: int) -> bool | None:
        """Check room for an optional output. Return None if the disk query failed."""
        try:
            return self._storage.lacks_room(needed)
        except OSError:
            logger.exception("The free space of the disk could not be read")
            return None

    def _settle_details(self, request: Details, no_room: bool | None, exitcode: int | None) -> None:
        """Turn what the measuring process left into the state of its request. The job is not touched."""
        job, item = request.job, request.item
        what = f"Job {job.job_id}, mix {item.target.file_id}"
        heard = exitcode == 0 and request.reported == "measured" and request.outcome is not None
        outcome: dict[str, object] = request.outcome if heard else {}
        problems: list[str] = []
        with self._lock:
            job.process = self._process = None
            if not heard:
                # Nothing more can be expected of a process that said nothing
                problems.append(INTERRUPTED_DETAILS)
            if "report" not in item.files:
                problems.append(NO_GRAPH)
            if heard:
                # Each half stands on its own: the master can be measured when the mix cannot be read again
                request.before, request.after = _loudness(outcome.get("before")), _loudness(outcome.get("after"))
                if request.before is None:
                    problems.append(NO_BEFORE)
                if request.after is None:
                    problems.append(NO_AFTER)
                if job.exported is None and not job.shared and job.references:
                    problems += self._export_profile(job, outcome, no_room)
            request.state = State.FAILED if problems else State.DONE
            request.error = " ".join(problems) or None
        if not heard:
            if request.reported == "crash":
                logger.error("%s: the measuring process raised an exception\n%s", what, request.text)
            else:
                logger.error("%s: the measuring process ended without a result, exit code %s", what, exitcode)
        failures = outcome.get("failures")
        if isinstance(failures, dict):
            for name, lost in FAILED_DETAILS_PARTS.items():
                trouble = failures.get(name)
                if isinstance(trouble, str):
                    logger.error("%s: %s\n%s", what, lost, trouble)

    def _export_profile(self, job: Job, outcome: dict[str, object], no_room: bool | None) -> list[str]:
        """Call with the lock held: link the profile that Details made for a single pair, or say why there is none.

        A disk that could not be asked is not called full. Whatever fails here costs the link and nothing else.
        """
        if no_room is not False:
            return [NO_PROFILE_ROOM if no_room else NO_PROFILE]
        exported = profile_output(job.folder.profile, job.references) if outcome.get("profile") is True else None
        if exported is None:
            return [NO_PROFILE_ROOM if self._no_room(0) else NO_PROFILE]
        try:
            # Listed before the job shows the link, so a link never comes ahead of its file
            self._storage.publish(job.folder, {"profile": exported})
        except OSError:
            logger.exception("Job %s: the reference profile could not be linked", job.job_id)
            return [NO_PROFILE]
        job.exported = exported
        return []

    def _fail(self, request: Details) -> None:
        """End a request after an error on the server side. The mastering of its job is over and is not touched."""
        self._stop_process(request.job)
        with self._lock:
            request.state = State.FAILED
            request.error = request.error or FAILED_DETAILS

    def _abandon(self, job: Job) -> None:
        """End a job after an error on the server side."""
        self._stop_process(job)
        with self._lock:
            if not job.cancel_requested:
                job.error = job.error or Failure(None, INTERRUPTED)

    def _stop_process(self, job: Job) -> None:
        """Terminate the process of the step that runs for a job, if there is one, and forget it."""
        process = job.process
        _terminate(process)
        if process is not None and process.pid is not None:
            process.join(STOP_TIMEOUT)
        with self._lock:
            job.process = self._process = None

    def _finish(self, job: Job, state: State) -> bool:
        """Call with the lock held: settle the period and the inputs before the state is visible.

        Return whether the folder should be wiped. A job is finished only once.
        """
        # A job that was cut short keeps every mix that made it, whatever its final state is
        finished = [item.target for item in job.items if item.state is State.DONE]
        keep = bool(finished)
        # Details can only be asked for a mix that finished, and only a single pair still needs its reference
        wanted = [*finished, *(job.references if keep and not job.shared else [])]
        wipe = self._storage.retire(job.folder, keep=keep, wanted=wanted)
        job.state = state
        return wipe

    def _start(
        self, run: Callable[..., None], task: Task | Analysis | Measurement, job: Job
    ) -> tuple["PipeEnd", BaseProcess]:
        """Start the temporary process of one step and return the end of its pipe that the server reads.

        A stop that came while the process was starting, before it had a PID, is carried out here, for the
        analysis and for a mix alike. The lock is held neither during the start nor during the wait.
        """
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=serve, args=(run, task, sender), daemon=True)
        with self._lock:
            job.process = self._process = process
        try:
            process.start()
        except BaseException:
            receiver.close()
            sender.close()
            with self._lock:
                job.process = self._process = None
            raise
        sender.close()
        with self._lock:
            # A cancel stops the mastering of a job. The Details of a mix that is finished are not mastering,
            # so they go on after a cancel; only the server closing stops them.
            stopping = self._closing or (job.cancel_requested and not isinstance(task, Measurement))
        if stopping:
            _terminate(process)
            process.join(STOP_TIMEOUT)
        return receiver, process

    def _listen(self, receiver: "PipeEnd", process: BaseProcess, feed: Callable[[], bool]) -> None:
        """Read the worker's messages until it exits, and wait for that exit."""
        sentinel = process.sentinel
        open_end = True
        exited = False
        while open_end and not exited:
            try:
                ready = wait([receiver, sentinel])
            except OSError:
                # Windows reports a closed pipe end with an error instead of EOF
                break
            for item in ready:
                if item is receiver:
                    if not feed():
                        open_end = False
                else:
                    exited = True
        if not exited:
            # The worker closed its end and is still leaving: give it a bounded time
            process.join(EXIT_TIMEOUT)
            _terminate(process)
            process.join()
        while _pending(receiver) and feed():
            pass

    def _feed(self, owner: Job | Item | Details, receiver: "PipeEnd") -> bool:
        """Handle the next worker message; return False when the worker closed its end."""
        try:
            kind, value = receiver.recv()
        except (EOFError, OSError):
            # Windows reports a closed pipe end with an error instead of EOF
            return False
        with self._lock:
            if kind == "reference" and isinstance(owner, Job):
                owner.reference = next((file for file in owner.references if file.path == value), None)
            elif kind in ("stage", "warning") and isinstance(owner, Item):
                owner.log(kind, value)
            elif kind == "measured" and isinstance(owner, Details):
                owner.outcome, owner.reported = value, kind
            elif kind == "nograph" and isinstance(owner, Item):
                owner.unreported = value
            else:
                owner.reported = kind
                owner.code, owner.text = value if kind == "error" else (None, value)
        return True

    def _stopped(self, job: Job) -> bool:
        with self._lock:
            return job.cancel_requested or job.error is not None

    def _out_of_room(self, job: Job, needed: int) -> bool:
        """Stop a job before it writes: a full disk must not cost the mixes that are done."""
        if not self._storage.lacks_room(needed):
            return False
        with self._lock:
            if job.error is None and not job.cancel_requested:
                job.error = Failure(None, NO_SPACE)
        logger.error("Job %s stopped: the disk of the server is full", job.job_id)
        return True

    def _no_archive(self, job: Job, failure: Failure) -> None:
        """Tell the job why it has no ZIP. The masters are not affected and stay where they are."""
        logger.warning("Job %s has no ZIP archive: %s", job.job_id, failure.message)
        with self._lock:
            job.archive_error = failure

    def _log(self, what: str, owner: Job | Item, state: State, failure: Failure | None, exitcode: int | None) -> None:
        if failure is None:
            logger.info("%s is %s", what, state.value)
        elif failure.code is not None:
            logger.warning("%s failed: %s", what, failure.message)
        elif owner.reported == "crash":
            logger.error("%s: the worker raised an exception\n%s", what, owner.text)
        else:
            logger.error("%s: the worker ended without a result, exit code %s", what, exitcode)


def _complete(item: Item) -> bool:
    # The graph had its own check as JSON; the RIFF header is for the WAVs
    return all(whole(output.path) for output in item.files.values() if output.kind != "report")


def _shown(details: Details) -> dict[str, object]:
    """The request for Details the way the API returns it: what there is, and nothing else."""
    shown: dict[str, object] = {"state": details.state}
    for name in ("before", "after", "error"):
        value: object = getattr(details, name)
        if value is not None:
            shown[name] = value
    return shown


def _loudness(value: object) -> dict[str, float | None] | None:
    return value if isinstance(value, dict) else None


def _pending(receiver: "PipeEnd") -> bool:
    try:
        return receiver.poll()
    except OSError:
        return False


def _terminate(process: BaseProcess | None) -> None:
    if process is not None and process.pid is not None:
        process.terminate()
