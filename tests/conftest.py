# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""A server for the tests and workers that they can put in charge of jobs."""

import importlib
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from .helpers import (
    ALBUM_WORKER,
    DETAILS_WORKER,
    HANDLER_WORKER,
    IDLE_WORKER,
    LIAR_WORKER,
    Server,
    library_message,
    profile_bytes,
    serve,
)

Worker = Callable[..., None]


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    yield from serve(tmp_path)


@pytest.fixture
def tight(tmp_path: Path) -> Iterator[Server]:
    """A server that takes little in one job: few files, few bytes, little decoded audio."""
    yield from serve(tmp_path, max_files=4, max_total_bytes=3 * 1024 * 1024, max_total_decoded_bytes=8 * 1024 * 1024)


@pytest.fixture(scope="session")
def workers(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SimpleNamespace]:
    """Test workers, written as modules on sys.path so that a spawned process can import them."""
    folder = tmp_path_factory.mktemp("worker")
    template = folder / "profile.mgprofile"
    template.write_bytes(profile_bytes())
    # The stand-ins send the real texts of the library, so that a test can compare with the library itself
    album = (
        ALBUM_WORKER.replace("$PROFILE", repr(str(template)))
        .replace("$SAME", repr(library_message(4005)))
        .replace("$SILENT", repr(library_message(4109)))
    )
    sources = (
        ("mgw_idle_worker", IDLE_WORKER),
        ("mgw_liar_worker", LIAR_WORKER),
        ("mgw_album_worker", album),
        ("mgw_details_worker", DETAILS_WORKER.replace("$PROFILE", repr(str(template)))),
        ("mgw_handler_worker", HANDLER_WORKER),
    )
    for name, source in sources:
        (folder / f"{name}.py").write_text(source, encoding="utf-8")
    sys.path.insert(0, str(folder))
    try:
        yield SimpleNamespace(
            idle=importlib.import_module("mgw_idle_worker").wait,
            liar=importlib.import_module("mgw_liar_worker"),
            album=importlib.import_module("mgw_album_worker"),
            details=importlib.import_module("mgw_details_worker"),
            handler=importlib.import_module("mgw_handler_worker").seen,
        )
    finally:
        sys.path.remove(str(folder))


@pytest.fixture
def idle(workers: SimpleNamespace) -> Worker:
    """A worker that reports the first stage and then waits to be stopped: no test depends on speed."""
    return workers.idle


@pytest.fixture
def liar(workers: SimpleNamespace) -> ModuleType:
    """Workers that report an outcome and then die instead of leaving normally."""
    return workers.liar


@pytest.fixture
def album(workers: SimpleNamespace) -> ModuleType:
    """Stand-ins for every step of a job with several mixes; the analysis one goes by `analyzer`."""
    return workers.album


@pytest.fixture
def measure(workers: SimpleNamespace) -> ModuleType:
    """Stand-ins for the process that measures one finished mix; the server takes them by `measurer`."""
    return workers.details


@pytest.fixture
def handler(workers: SimpleNamespace) -> Worker:
    """A worker that says whether its process ignores Ctrl+C, and ends."""
    return workers.handler
