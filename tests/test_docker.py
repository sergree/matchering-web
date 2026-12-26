# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The server of the Docker image: how it starts, what it cleans from the volume, and how it stops."""

import errno
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import webbrowser
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest

import matchering_web
from matchering_web import cli, docker, sweep
from matchering_web.app import API
from matchering_web.jobs import State

from .helpers import MARKER, assert_download, master_directly, until, wav_bytes
from .test_cli import NOWINDOW, Command, paused_upload, written
from .test_sweep import link, old_volume

USING = "matchering-web: Another Matchering Web is using {data}. Stop it first, or give this one a volume of its own.\n"
BOX = "Devices on your network can open http://192.168.1.10:8360/\n"
# What the server makes in a volume, and nothing more
OWN = ["files", "jobs", "matchering-web.lock", "spool"]
FINAL = ("done", "partial", "failed", "cancelled")


class Run(Command):
    """The server of the image, run in a thread of this process with the settings of a container."""

    data: Path

    @property
    def cache(self) -> Path:
        return self.data / docker.CACHE

    def _run(self, *args: str) -> None:
        try:
            self.code = docker.main()
        finally:
            self.ended.set()

    def finish(self, within: float = 120) -> int:
        """Do what docker stop does, and return the code the server ends with."""
        self.server.handle_exit(signal.SIGTERM, None)
        assert self.ended.wait(within), "The server did not stop"
        assert self.code == 0
        return self.code


@pytest.fixture
def container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Run]:
    """A free port, an empty data folder, and nothing that the server may open."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    data = tmp_path / "data"
    monkeypatch.setenv("MGW_DATA_DIR", str(data))
    # This computer stays closed to the network: no test binds every interface
    monkeypatch.setenv("MGW_HOST", "127.0.0.1")
    monkeypatch.setenv("MGW_PORT", str(port))
    monkeypatch.delenv("MGW_ALLOWED_HOST", raising=False)
    run = Run(cli.Server, port, monkeypatch)
    run.data = data

    def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The server of the image opened something")

    monkeypatch.setattr(webbrowser, "open_new_tab", never)
    yield run
    if run.thread is not None and run.thread.is_alive():
        run.server.handle_exit(signal.SIGTERM, None)
        run.thread.join(120)


def another(current: Run, monkeypatch: pytest.MonkeyPatch) -> Run:
    """One more server for the same container: its port and its volume."""
    run = Run(cli.Server, current.port, monkeypatch)
    run.data = current.data
    return run


def upload(client: httpx2.Client, name: str, data: bytes) -> dict[str, Any]:
    response = client.post(f"{API}/files", headers=MARKER, files={"file": (name, data, "audio/wav")})
    assert response.status_code == 201, response.text
    return response.json()


def start(client: httpx2.Client, mix: str, reference: str) -> str:
    body = {"target_ids": [mix], "reference_ids": [reference]}
    response = client.post(f"{API}/jobs", headers={**MARKER, "Idempotency-Key": "key"}, json=body)
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


def settled(client: httpx2.Client, job_id: str) -> dict[str, Any]:
    """Poll until the job can no longer change, and return its status."""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status = client.get(f"{API}/jobs/{job_id}").json()
        if status["state"] in FINAL:
            return status
        time.sleep(0.01)
    raise AssertionError(f"Job {job_id} did not finish: {status}")


def paired(client: httpx2.Client) -> dict[str, Any]:
    """Open a session, upload a pair, master it, and return the mix of the job."""
    client.post(f"{API}/session", headers=MARKER)
    mix, reference = (
        upload(client, "mix.wav", wav_bytes(4, seed=1)),
        upload(client, "reference.wav", wav_bytes(4, seed=2)),
    )
    status = settled(client, start(client, mix["file_id"], reference["file_id"]))
    assert status["state"] == "done"
    return status["items"][0]


def test_a_worker_that_loads_the_module_of_the_image_again_starts_no_server(tmp_path: Path) -> None:
    """A process that masters a mix loads the module again, as it does after python -m."""
    assert matchering_web.__file__ is not None
    sources = Path(matchering_web.__file__).resolve().parent.parent
    loaded = "import runpy; runpy.run_module('matchering_web.docker', run_name='__mp_main__', alter_sys=True)"
    done = subprocess.run(
        [sys.executable, "-B", "-c", loaded],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(sources)},
        capture_output=True,
        timeout=120,
        creationflags=NOWINDOW,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b""), done


def captured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[tuple[str, int]]:
    """A data folder, and a list of what the server binds: nothing listens anywhere."""
    monkeypatch.setenv("MGW_DATA_DIR", str(tmp_path / "data"))
    bound: list[tuple[str, int]] = []
    monkeypatch.setattr(docker, "_bind", lambda port, host=cli.HOST: bound.append((host, port)) or socket.socket())

    class Seen:
        def __init__(self, config: Any, ready: Any) -> None:
            self.ready = ready

        def run(self, sockets: Any = None) -> None:
            self.ready()

    monkeypatch.setattr(cli, "Server", Seen)
    return bound


@pytest.fixture(autouse=True)
def warnings_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The server of the image reports what it cleaned at INFO: it has to turn that on by itself."""
    monkeypatch.setenv("TMPDIR", os.environ.get("TMPDIR", ""))
    monkeypatch.setattr(tempfile, "tempdir", tempfile.gettempdir())
    logger = logging.getLogger("matchering_web")
    level = logger.level
    logger.setLevel(logging.WARNING)
    yield
    logger.setLevel(level)


@pytest.mark.parametrize("empty", [None, ""], ids=["unset", "empty"])
def test_by_default_the_server_binds_every_interface_on_port_8360(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], empty: str | None
) -> None:
    if empty is None:
        monkeypatch.delenv("MGW_HOST", raising=False)
    else:
        monkeypatch.setenv("MGW_HOST", empty)
    monkeypatch.delenv("MGW_PORT", raising=False)
    monkeypatch.delenv("MGW_ALLOWED_HOST", raising=False)
    bound = captured(monkeypatch, tmp_path)
    made: list[object] = []
    monkeypatch.setattr(docker, "create_app", lambda settings, installation: made.append(installation))
    assert docker.main() == 0
    shown = capsys.readouterr()
    assert bound == [("0.0.0.0", 8360)] and made == ["docker"]
    assert (shown.out, shown.err) == ("Matchering Web is at http://127.0.0.1:8360/\n", "")
    assert sorted(path.name for path in (tmp_path / "data" / docker.CACHE).iterdir()) == OWN


def test_the_host_the_port_and_the_allowed_address_come_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MGW_HOST", "127.0.0.1")
    monkeypatch.setenv("MGW_PORT", "8377")
    monkeypatch.setenv("MGW_ALLOWED_HOST", "192.168.1.10:8360")
    bound = captured(monkeypatch, tmp_path)
    settings: list[Any] = []
    monkeypatch.setattr(docker, "create_app", lambda chosen, installation: settings.append((chosen, installation)))
    assert docker.main() == 0
    shown = capsys.readouterr()
    assert bound == [("127.0.0.1", 8377)]
    assert shown.out == f"Matchering Web is at http://127.0.0.1:8377/\n{BOX}" and shown.err == ""
    assert settings[0][0].allowed_host == "192.168.1.10:8360" and settings[0][1] == "docker"


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("MGW_PORT", "8360.5", "MGW_PORT must be a whole number from 1 to 65535, not '8360.5'."),
        ("MGW_HOST", "not a host", "MGW_HOST must be an address of this container, not 'not a host'."),
        (
            "MGW_ALLOWED_HOST",
            "http://192.168.1.10:8360",
            "MGW_ALLOWED_HOST must be a host name with an optional port, such as 192.168.1.10:8360, "
            "not 'http://192.168.1.10:8360'",
        ),
    ],
)
def test_a_setting_that_cannot_work_stops_the_server_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    container: Run,
    name: str,
    value: str,
    message: str,
) -> None:
    monkeypatch.setenv(name, value)
    container.data.mkdir()
    (container.data / "kept.txt").write_bytes(b"theirs")
    real, bound = docker._bind, []

    def spy(port: int, host: str = cli.HOST) -> Any:
        # An address that does not exist fails right here, before any port is taken
        assert name == "MGW_HOST", "The server went past its settings"
        bound.append(host)
        return real(port, host)

    monkeypatch.setattr(docker, "_bind", spy)
    assert docker.main() == 1
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == f"matchering-web: {message}\n"
    assert bound == (["not a host"] if name == "MGW_HOST" else [])
    assert (container.data / "kept.txt").read_bytes() == b"theirs"


def test_a_port_of_another_program_stops_the_server_with_a_message(
    container: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with cli._bind(container.port) as taken:
        taken.listen()
        monkeypatch.setattr(docker, "create_app", lambda *args, **kwargs: pytest.fail("The server went past its port"))
        assert docker.main() == 1
    shown = capsys.readouterr()
    assert shown.err == f"matchering-web: Port {container.port} is already in use. Set MGW_PORT to another port.\n"


@pytest.mark.parametrize("failure", ["port", "cache", "write"])
def test_failed_start_preserves_both_versions_of_the_cache(
    container: Run, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    old_volume(container.data, {"mix.wav": b"old"}, ["mix.wav"], [])
    database = container.data / "db.sqlite3"
    before = database.read_bytes()
    container.cache.mkdir()
    (container.cache / sweep.LOCK).touch()
    upload = container.cache / "files" / ("a" * 43)
    upload.parent.mkdir()
    upload.write_bytes(b"new")
    monkeypatch.setattr(docker, "_serve", lambda *args: pytest.fail("The server started"))
    if failure == "port":
        with cli._bind(container.port) as taken:
            taken.listen()
            assert docker.main() == 1
    else:
        if failure == "cache":
            (container.cache / "jobs").write_bytes(b"not a directory")
        else:

            def denied(*args: Any, **kwargs: Any) -> None:
                raise PermissionError(errno.EACCES, "Permission denied")

            monkeypatch.setattr(tempfile, "mkstemp", denied)
        assert docker.main() == 1
    assert (container.data / "media" / "mix.wav").read_bytes() == b"old"
    assert database.read_bytes() == before
    assert upload.read_bytes() == b"new"
    with cli._bind(container.port):
        pass
    handle = sweep.hold(str(container.cache))
    assert handle is not None
    os.close(handle)


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (errno.EADDRNOTAVAIL, "MGW_HOST must be an address of this container"),
        (errno.EACCES, "Cannot bind"),
    ],
)
def test_a_bind_error_only_blames_the_port_if_it_is_in_use(
    container: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code: int, reason: str
) -> None:
    def fail(port: int, host: str) -> socket.socket:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(docker, "_bind", fail)
    assert docker.main() == 1
    message = capsys.readouterr().err
    assert reason in message and "127.0.0.1" in message and "already in use" not in message


def test_the_server_opens_the_volume_and_tells_its_page_that_it_runs_in_docker(
    container: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    if not cli.INTERFACE.is_file():
        pytest.skip("Run npm run build in frontend to test the page")
    container.start()
    out = ""
    deadline = time.monotonic() + 30
    while "Matchering Web is at" not in out and time.monotonic() < deadline:
        out += capsys.readouterr().out
        time.sleep(0.005)
    assert out == f"Matchering Web is at http://127.0.0.1:{container.port}/\n"
    client = container.client()
    info = client.get("/ui.json")
    assert info.status_code == 200 and info.json()["installation"] == "docker"
    home = client.get("/")
    assert home.status_code == 200 and "default-src 'self'" in home.headers["content-security-policy"]
    assert sorted(path.name for path in container.cache.iterdir()) == OWN


def test_what_a_run_leaves_in_the_volume_stays_until_the_next_run_removes_it(
    container: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    container.start()
    client = container.client()
    item = paired(client)
    files, _ = master_directly(tmp_path / "direct", wav_bytes(4, seed=1), wav_bytes(4, seed=2))
    assert_download(client.get(item["wav16"]), files["wav16"], "wav16")
    (container.data / "my-notes.txt").write_bytes(b"keep me")
    alike = container.data / "files-old"
    alike.mkdir()
    (alike / "upload").write_bytes(b"alike")
    before = sorted(path.name for path in (container.cache / "files").iterdir())
    assert len(before) == 2 and list((container.cache / "jobs").iterdir())
    container.finish()
    assert sorted(path.name for path in (container.cache / "files").iterdir()) == before
    with cli._bind(container.port):
        pass
    caplog.clear()
    second = another(container, monkeypatch)
    second.start()
    assert list((container.cache / "files").iterdir()) == [] and list((container.cache / "jobs").iterdir()) == []
    assert (container.data / "my-notes.txt").read_bytes() == b"keep me" and (alike / "upload").exists()
    assert f"that earlier runs left in {container.cache}" in caplog.text
    assert paired(second.client())["state"] == "done"
    second.finish()


def test_what_matchering_web_0_1_left_in_the_volume_goes_when_the_volume_opens(
    container: Run, caplog: pytest.LogCaptureFixture
) -> None:
    old_volume(container.data, {"mix.wav": b"old" * 100}, ["mix.wav"], [])
    (container.data / "media" / "theirs.txt").write_bytes(b"theirs")
    container.start()
    assert sorted(path.name for path in container.data.iterdir()) == [docker.CACHE, "media"]
    assert [entry.name for entry in (container.data / "media").iterdir()] == ["theirs.txt"]
    assert "Removed 1 files of Matchering Web 0.1" in caplog.text
    assert paired(container.client())["state"] == "done"
    container.finish()


def test_a_second_server_on_the_same_volume_leaves_its_files_to_the_one_that_runs(
    container: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    container.start()
    client = container.client()
    item = paired(client)
    files, _ = master_directly(tmp_path / "direct", wav_bytes(4, seed=1), wav_bytes(4, seed=2))
    other = another(container, monkeypatch)
    other.launch()
    assert other.ended.wait(60) and other.code == 1
    _, err = written(capsys, "Another Matchering Web is using")
    assert err == USING.format(data=container.data)
    assert list((container.cache / "jobs").iterdir()) and list((container.cache / "files").iterdir())
    assert_download(client.get(item["wav24"]), files["wav24"], "wav24")
    container.finish()
    other = another(container, monkeypatch)
    other.start()
    assert list((container.cache / "files").iterdir()) == []
    other.finish()


@pytest.mark.parametrize("busy", ["a job", "an upload"])
def test_the_signal_of_docker_stop_ends_the_server_whatever_is_in_progress(
    container: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, busy: str
) -> None:
    container.start()
    client = container.client()
    if busy == "an upload":
        paused = paused_upload(container.port)
        try:
            container.finish(within=30)
        finally:
            paused.close()
    else:
        client.post(f"{API}/session", headers=MARKER)
        mix = upload(client, "mix.wav", wav_bytes(60, seed=1, channels=2))
        reference = upload(client, "reference.wav", wav_bytes(60, seed=2, channels=2))
        job_id = start(client, mix["file_id"], reference["file_id"])
        until(lambda: container.app.state.jobs.process is not None, 60)
        container.finish()
        jobs = container.app.state.jobs
        assert jobs._jobs[job_id].state is State.CANCELLED
    assert "Traceback" not in caplog.text
    assert container.app.state.jobs.process is None
    with cli._bind(container.port):
        pass
    assert sorted(path.name for path in container.cache.iterdir()) == OWN
    next_run = another(container, monkeypatch)
    next_run.start()
    assert paired(next_run.client())["state"] == "done"
    next_run.finish()


def test_a_large_upload_is_spooled_on_the_volume_and_the_spool_is_empty_afterwards(
    container: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    container.start()
    client = container.client()
    client.post(f"{API}/session", headers=MARKER)
    data = wav_bytes(8, seed=1, channels=2, subtype="FLOAT")
    assert len(data) > 2 * 1024 * 1024
    # TemporaryFile has no directory entry on Linux. Observe the actual rollover and close on all platforms.
    spool = container.cache / "spool"
    opened: list[Any] = []
    real = tempfile.TemporaryFile

    def track(*args: Any, **kwargs: Any) -> Any:
        assert Path(kwargs.get("dir") or tempfile.gettempdir()) == spool
        handle = real(*args, **kwargs)
        opened.append(handle)
        return handle

    monkeypatch.setattr(tempfile, "TemporaryFile", track)
    upload(client, "large.wav", data)
    assert len(opened) == 1
    until(lambda: opened[0].closed, 30)
    assert not list(spool.iterdir())
    assert len(list((container.cache / "files").iterdir())) == 1


def assert_volume_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail immediately if the server would start on a volume it should have rejected."""
    monkeypatch.setattr(docker, "_bind", lambda *args: pytest.fail("The server bound a port"))
    assert docker.main() == 1


def test_a_file_where_the_server_needs_a_folder_stops_it_with_a_message(
    container: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    handle = sweep.hold(str(container.cache))
    assert handle is not None
    os.close(handle)
    (container.cache / "files").write_bytes(b"a file of the user")

    assert_volume_refused(monkeypatch)
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == (
        f"matchering-web: Matchering Web needs a private folder at {container.cache}. Choose another data directory.\n"
    )
    # A failed startup must release its lock as well
    handle = sweep.hold(str(container.cache))
    assert handle is not None
    os.close(handle)
    assert (container.cache / "files").read_bytes() == b"a file of the user"


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (
            errno.EACCES,
            "Matchering Web cannot write to {data}: it belongs to another user. "
            "Start the container as root, which lets it prepare the volume.",
        ),
        (errno.EROFS, "Matchering Web cannot write to {data}: the volume is read-only."),
    ],
)
def test_a_volume_that_cannot_be_written_to_stops_the_server_with_a_message(
    container: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: int, message: str
) -> None:
    def refused(dir: str, prefix: str = "", **kwargs: Any) -> tuple[int, str]:
        raise OSError(failure, os.strerror(failure), dir)

    monkeypatch.setattr(tempfile, "mkstemp", refused)
    assert_volume_refused(monkeypatch)
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == f"matchering-web: {message.format(data=container.cache)}\n"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no permissions of a folder to take away")
def test_a_volume_of_another_user_stops_the_server_with_a_message(
    container: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    container.data.mkdir(mode=0o500)
    try:
        assert_volume_refused(monkeypatch)
    finally:
        container.data.chmod(0o700)
    shown = capsys.readouterr()
    assert shown.err.startswith(
        f"matchering-web: Matchering Web cannot write to {container.cache}: it belongs to another user. "
    )


def test_where_no_lock_can_be_made_the_server_runs_and_what_lies_in_the_volume_stays(
    container: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def unsupported(handle: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(sweep, "_lock", unsupported)
    old_volume(container.data, {"mix.wav": b"old"}, ["mix.wav"], [])
    container.cache.mkdir()
    (container.cache / sweep.LOCK).touch()
    previous = container.cache / "files" / ("a" * 43)
    previous.parent.mkdir()
    previous.write_bytes(b"left")
    container.start()
    assert previous.read_bytes() == b"left"
    assert (container.data / "media" / "mix.wav").read_bytes() == b"old"
    assert (container.data / "db.sqlite3").is_file()
    assert "cannot be locked on this file system" in caplog.text
    container.finish()


def test_first_run_leaves_other_applications_files_on_the_volume(container: Run) -> None:
    files = [container.data / name / "keep.txt" for name in ("files", "jobs", "spool")]
    for path in files:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"mine")
    container.start()
    assert all(path.read_bytes() == b"mine" for path in files)
    container.finish()


def test_a_preexisting_directory_without_our_lock_is_not_adopted(
    container: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = container.cache / "files" / "notes"
    document.parent.mkdir(parents=True)
    document.write_bytes(b"mine")
    assert_volume_refused(monkeypatch)
    assert document.read_bytes() == b"mine"
    assert not (container.cache / sweep.LOCK).exists()


@pytest.mark.parametrize("name", ["files", "jobs", "spool"])
def test_a_link_cannot_redirect_the_cache(container: Run, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = container.data / "outside"
    outside.mkdir(parents=True)
    handle = sweep.hold(str(container.cache))
    assert handle is not None
    os.close(handle)
    link(outside, container.cache / name, folder=True)
    assert_volume_refused(monkeypatch)
    assert not list(outside.iterdir())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no root to give up")
@pytest.mark.parametrize("legacy", [False, True])
def test_as_root_the_own_paths_belong_to_the_user_of_the_app_and_root_is_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    pwd = pytest.importorskip("pwd")
    data = tmp_path / "data"
    calls: list[tuple[Any, ...]] = []
    user = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir="/app")
    monkeypatch.setattr(pwd, "getpwnam", lambda name: calls.append(("user", name)) or user)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "fchown", lambda *args: calls.append(("fchown", *args)))
    monkeypatch.setattr(os, "chown", lambda *args, follow_symlinks: calls.append(("chown", *args, follow_symlinks)))
    for name in ("setgroups", "setgid", "setuid", "seteuid"):
        monkeypatch.setattr(os, name, lambda value, name=name: calls.append((name, value)))
    monkeypatch.setenv("HOME", os.environ.get("HOME", ""))
    if legacy:
        (tmp_path / sweep.OLD_DATABASE).touch()
    monkeypatch.setattr(docker, "old", lambda volume: calls.append(("old", volume)))
    monkeypatch.setattr(docker, "leftovers", lambda folder: calls.append(("leftovers", folder)))
    uid = docker._run_as_user(str(tmp_path), str(data), 42)
    assert calls == [
        ("user", "matchering"),
        ("fchown", 42, 1000, 1000),
        ("chown", str(data), 1000, 1000, False),
        ("setgroups", []),
        ("setgid", 1000),
        ("seteuid" if legacy else "setuid", 1000),
    ]
    assert os.environ["HOME"] == "/app"
    calls.clear()
    docker._clean(str(tmp_path), str(data), uid)
    if legacy:
        assert calls == [("seteuid", 0), ("old", str(tmp_path)), ("setuid", 1000), ("leftovers", str(data))]
    else:
        assert calls == [("old", str(tmp_path)), ("leftovers", str(data))]
