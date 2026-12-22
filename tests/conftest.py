# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""A server for the tests and workers that they can put in charge of jobs."""

import importlib
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from .helpers import IDLE_WORKER, LIAR_WORKER, Server, serve

Worker = Callable[..., None]


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    yield from serve(tmp_path)


@pytest.fixture(scope="session")
def workers(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SimpleNamespace]:
    """Test workers, written as modules on sys.path so that a spawned process can import them."""
    folder = tmp_path_factory.mktemp("worker")
    for name, source in (("mgw_idle_worker", IDLE_WORKER), ("mgw_liar_worker", LIAR_WORKER)):
        (folder / f"{name}.py").write_text(source, encoding="utf-8")
    sys.path.insert(0, str(folder))
    try:
        yield SimpleNamespace(
            idle=importlib.import_module("mgw_idle_worker").wait,
            liar=importlib.import_module("mgw_liar_worker"),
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
