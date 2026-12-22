# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""One queue for all sessions, with one temporary worker process at a time."""

import logging
import multiprocessing
import os
import queue
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from multiprocessing.connection import wait
from multiprocessing.process import BaseProcess
from typing import TYPE_CHECKING

import matchering as mg

from .storage import File, JobFolder, Session, Storage

if TYPE_CHECKING:
    import sys

    if sys.platform == "win32":
        from multiprocessing.connection import PipeConnection as PipeEnd
    else:
        from multiprocessing.connection import Connection as PipeEnd

logger = logging.getLogger(__name__)

SWEEP_INTERVAL = 10.0
STOP_TIMEOUT = 10.0
# Time for a worker that has closed its pipe to leave on its own
EXIT_TIMEOUT = 10.0
INTERRUPTED = "Processing was interrupted. Try again."


class State(StrEnum):
    """Where a job is."""

    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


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
FINISHED = frozenset({State.DONE, State.FAILED, State.CANCELLED})
ACTIVE = frozenset({State.RUNNING, State.CANCELLING})


class Conflict(Exception):
    """An idempotency key that the session already used for a different request."""


@dataclass(frozen=True)
class Task:
    """The paths that a worker process needs."""

    target: str
    reference: str
    wav16: str
    wav24: str
    preview_target: str
    preview_result: str


@dataclass(frozen=True)
class Failure:
    """Why a track has no master."""

    code: int | None
    message: str


@dataclass(eq=False)
class Job:
    """One mastering request and what the server knows about its progress."""

    job_id: str
    folder: JobFolder
    key: str
    target: File
    reference: File
    state: State = State.QUEUED
    stage: Stage | None = None
    error: Failure | None = None
    reported: str | None = None
    code: int | None = None
    text: str | None = None
    cancel_requested: bool = False
    process: BaseProcess | None = None


def split_code(message: str) -> tuple[int | None, str]:
    """Split a library message such as "4005: The TARGET..." into its code and its text."""
    code, separator, text = message.partition(": ")
    return (int(code), text) if separator and code.isdecimal() else (None, message)


def _master(task: Task, sender: "PipeEnd") -> None:
    """Run in the temporary process: master one pair and report back to the server."""
    mg.log(info_handler=lambda message: sender.send(("stage", message)), show_codes=True)
    try:
        mg.process(
            target=task.target,
            reference=task.reference,
            results=[mg.pcm16(task.wav16), mg.pcm24(task.wav24)],
            preview_target=mg.pcm16(task.preview_target),
            preview_result=mg.pcm16(task.preview_result),
        )
    except mg.ModuleError as error:
        sender.send(("error", str(error)))
    except Exception:
        sender.send(("crash", traceback.format_exc()))
    else:
        sender.send(("done", None))
    finally:
        sender.close()


class JobManager:
    """Queue the jobs of all sessions and run them one after another."""

    def __init__(self, storage: Storage, link_base: str, worker: Callable[[Task, "PipeEnd"], None] = _master) -> None:
        self.worker = worker
        self._storage = storage
        self._link_base = link_base
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue[Job | None] = queue.SimpleQueue()
        self._jobs: dict[str, Job] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._thread: threading.Thread | None = None
        self._process: BaseProcess | None = None

    def start(self) -> None:
        thread = threading.Thread(target=self._serve, name="matchering-web-jobs", daemon=True)
        thread.start()
        self._thread = thread

    def stop(self) -> None:
        """Stop the queue and leave no worker process behind."""
        wipes: list[JobFolder] = []
        with self._lock:
            for job in self._jobs.values():
                if job.state in FINISHED:
                    continue
                job.cancel_requested = True
                if job.state is State.QUEUED:
                    # Decided under the lock, so the queue never starts this job
                    job.state = State.CANCELLED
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
        """The worker process of the running job."""
        return self._process

    def submit(self, session: Session, target_id: str, reference_id: str, key: str) -> Job | None:
        """Add a job, or return the one that the session started earlier with the same key.

        Return None when a file is unknown or expired.
        """
        with self._lock:
            known = self._keys.get((session.token, key))
            if known is not None:
                job = self._jobs[known]
                if self._storage.ready(job.folder):
                    if (job.target.file_id, job.reference.file_id) != (target_id, reference_id):
                        raise Conflict(key)
                    return job
                # The storage period of that job is over, so its key is free again
                del self._keys[(session.token, key)]
            target = self._storage.file(session, target_id)
            reference = self._storage.file(session, reference_id)
            if target is None or reference is None:
                return None
            folder = self._storage.create_job(session, [target, reference])
            if folder is None:
                return None
            job = Job(folder.job_id, folder, key, target, reference)
            self._jobs[job.job_id] = job
            self._keys[(session.token, key)] = job.job_id
        self._queue.put(job)
        return job

    def cancel(self, job: Job) -> None:
        """Remove a queued job or stop a running one; a finished job stays as it is."""
        wipe = False
        process = None
        with self._lock:
            if job.state in FINISHED:
                return
            job.cancel_requested = True
            if job.state is State.QUEUED:
                job.state = State.CANCELLED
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
            state = job.state
            item: dict[str, object] = {
                "target_id": job.target.file_id,
                "state": State.RUNNING if state is State.CANCELLING else state,
            }
            if job.stage is not None and state in ACTIVE:
                item["stage"] = job.stage
            if job.error is not None:
                item["error"] = {"code": job.error.code, "message": job.error.message}
            if state is State.DONE:
                for output_id, output in job.folder.outputs.items():
                    item[output.kind] = f"{self._link_base}/{job.job_id}/files/{output_id}"
            expires = job.folder.expires_at if job.folder.retired else None
            return {
                "job_id": job.job_id,
                "state": state,
                "items": [item],
                "expires_at": None if expires is None else datetime.fromtimestamp(expires, UTC),
            }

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
                job = self._queue.get(timeout=SWEEP_INTERVAL)
            except queue.Empty:
                self._clean()
                continue
            if job is None:
                return
            try:
                self._run(job)
            except Exception:
                logger.exception("Job %s could not run", job.job_id)
                self._abandon(job)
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
        paths = {output.kind: output.path for output in job.folder.outputs.values()}
        task = Task(job.target.path, job.reference.path, **paths)
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=self.worker, args=(task, sender), daemon=True)
        with self._lock:
            job.process = self._process = process
        try:
            process.start()
        except BaseException:
            receiver.close()
            sender.close()
            raise
        sender.close()
        if job.cancel_requested:
            # The job was cancelled between queueing the process and starting it
            process.terminate()
        try:
            self._listen(job, receiver, process)
        finally:
            receiver.close()
        self._settle(job, process.exitcode)

    def _listen(self, job: Job, receiver: "PipeEnd", process: BaseProcess) -> None:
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
                    if not self._feed(job, receiver):
                        open_end = False
                else:
                    exited = True
        if not exited:
            # The worker closed its end and is still leaving: give it a bounded time
            process.join(EXIT_TIMEOUT)
            _terminate(process)
            process.join()
        while _pending(receiver) and self._feed(job, receiver):
            pass

    def _feed(self, job: Job, receiver: "PipeEnd") -> bool:
        """Handle the next worker message; return False when the worker closed its end."""
        try:
            kind, value = receiver.recv()
        except (EOFError, OSError):
            # Windows reports a closed pipe end with an error instead of EOF
            return False
        code, text = split_code(value) if kind in ("stage", "error") else (None, value)
        with self._lock:
            if kind == "stage":
                if code in STAGES:
                    job.stage = STAGES[code]
            else:
                job.reported, job.code, job.text = kind, code, text
        return True

    def _settle(self, job: Job, exitcode: int | None) -> None:
        """Turn the last message of the worker and its exit code into the final state."""
        with self._lock:
            if job.state in FINISHED:
                return
            if job.reported == "done" and exitcode == 0 and _complete(job.folder):
                state, failure, keep = State.DONE, None, True
            elif job.reported == "error" and exitcode == 0 and job.code is not None:
                state, failure, keep = State.FAILED, Failure(job.code, job.text or INTERRUPTED), False
            elif job.cancel_requested:
                # The stop came from the client, whatever the worker had reached by then
                state, failure, keep = State.CANCELLED, None, False
            else:
                state, failure, keep = State.FAILED, Failure(None, INTERRUPTED), False
            wipe = self._finish(job, state, failure, keep)
        self._report(job, state, failure, exitcode)
        if wipe:
            self._storage.wipe(job.folder)

    def _abandon(self, job: Job) -> None:
        """End a job after an error on the server side."""
        process = job.process
        _terminate(process)
        if process is not None and process.pid is not None:
            process.join(STOP_TIMEOUT)
        with self._lock:
            cancelled = job.cancel_requested
            state, failure = State.CANCELLED, None
            if not cancelled:
                state, failure = State.FAILED, Failure(None, INTERRUPTED)
            wipe = self._finish(job, state, failure, False)
        self._report(job, state, failure, None)
        if wipe:
            self._storage.wipe(job.folder)

    def _finish(self, job: Job, state: State, failure: Failure | None, keep: bool) -> bool:
        """Call with the lock held: settle the period and the inputs before the state is visible.

        Return whether the folder should be wiped. A job is finished only once.
        """
        wipe = self._storage.retire(job.folder, keep)
        job.process = self._process = None
        job.state, job.error = state, failure
        return wipe

    def _report(self, job: Job, state: State, failure: Failure | None, exitcode: int | None) -> None:
        if failure is None:
            logger.info("Job %s is %s", job.job_id, state.value)
        elif failure.code is not None:
            logger.warning("Job %s failed: %s", job.job_id, failure.message)
        elif job.reported == "crash":
            logger.error("Job %s: the worker raised an exception\n%s", job.job_id, job.text)
        else:
            logger.error("Job %s: the worker ended without a result, exit code %s", job.job_id, exitcode)


def _complete(folder: JobFolder) -> bool:
    try:
        return all(os.path.getsize(output.path) > 0 for output in folder.outputs.values())
    except OSError:
        return False


def _pending(receiver: "PipeEnd") -> bool:
    try:
        return receiver.poll()
    except OSError:
        return False


def _terminate(process: BaseProcess | None) -> None:
    if process is not None and process.pid is not None:
        process.terminate()
