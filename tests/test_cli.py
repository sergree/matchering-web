# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The command of the package: how it starts, what it opens, and what it leaves behind."""

import logging
import multiprocessing
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable, Iterator
from http.client import HTTPConnection
from importlib.metadata import entry_points
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import httpx2
import matchering as mg
import pytest
from uvicorn.lifespan.on import LifespanOn

import matchering_web
from matchering_web import cli
from matchering_web.app import API, COOKIE
from matchering_web.jobs import Job, JobManager
from matchering_web.worker import Analysis, Measurement, Task, analyze, master, measure

from .helpers import MARKER, Api, assert_download, master_directly, until, wav_bytes

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from matchering_web.storage import Storage
    from matchering_web.worker import PipeEnd

BUSY = "Close the program that uses it, or set MGW_PORT to another port."
OPENING = "Matchering Web is at {address}\nPress Ctrl+C to stop it.\n"
NO_BROWSER = "The browser could not be opened. Enter {address} in your browser.\n"
GAVE_UP = "matchering-web: Matchering Web could not start. The messages above say why.\n"
ABOUT = "Run Matchering Web locally and open it in your browser."
NO_BROWSER_HELP = "--no-browser print the address without opening a browser"
VARIABLES = (
    "Set MGW_PORT to change the default port (8360). Set MGW_DATA_DIR to choose where to store temporary files."
    " Press Ctrl+C to stop."
)
# A process that a test starts shows no window, whatever started the tests
NOWINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class Held:
    """A stand-in for the browser that keeps its opening open until the test lets it end."""

    def __init__(self) -> None:
        self.addresses: list[str] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.done = threading.Event()

    def __call__(self, address: str) -> bool:
        self.addresses.append(address)
        self.entered.set()
        self.release.wait(60)
        self.done.set()
        return True


class Command:
    """The command, run in a thread of this process on a port that nothing else uses."""

    def __init__(self, server: Any, port: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.port = port
        self.address = f"http://127.0.0.1:{port}/"
        self.servers: list[cli.Server] = []
        self.opened: list[str] = []
        self.code: int | None = None
        self.ended = threading.Event()
        self.at_once = False
        self.built = 0
        self.thread: threading.Thread | None = None
        self.monkeypatch = monkeypatch
        run = self

        class Seen(server):
            def __init__(seen, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                run.servers.append(seen)
                if run.at_once:
                    # What a Ctrl+C does while the server is still starting
                    seen.should_exit = True

        monkeypatch.setattr(cli, "Server", Seen)

    @property
    def server(self) -> cli.Server:
        assert self.servers, "The command built no server"
        return self.servers[-1]

    @property
    def app(self) -> "FastAPI":
        return cast("FastAPI", self.server.config.app)

    def launch(self, *args: str, browser: Callable[[str], Any] | None = None) -> None:
        """Run the command with these options, and with the browser of the system replaced."""
        self.ended.clear()
        self.code = None
        self.built = len(self.servers)
        # With no stand-in of its own, the command reports the address here instead of opening anything
        self.monkeypatch.setattr(webbrowser, "open_new_tab", browser if browser is not None else self.opened.append)
        self.thread = threading.Thread(target=self._run, args=args, daemon=True)
        self.thread.start()

    def start(self, *args: str, browser: Callable[[str], Any] | None = None) -> None:
        """Run the command with these options, and wait until its page is ready."""
        self.launch(*args, browser=browser)
        until(lambda: len(self.servers) > self.built or self.ended.is_set(), 120)
        if not self.ended.is_set():
            until(lambda: self.server.started or self.ended.is_set(), 120)
        assert not self.ended.is_set(), f"The command ended at once with {self.code}"

    def _run(self, *args: str) -> None:
        try:
            self.code = cli.main(list(args))
        finally:
            self.ended.set()

    def stop(self, presses: int = 1, within: float = 120) -> int:
        """Press Ctrl+C as many times as a user might, and return the code the command ends with."""
        for _ in range(presses):
            self.server.handle_exit(signal.SIGINT, None)
        assert self.ended.wait(within), "The command did not stop"
        assert self.code == 0
        return self.code

    def client(self) -> httpx2.Client:
        return httpx2.Client(base_url=f"http://127.0.0.1:{self.port}", trust_env=False, timeout=60)


def listing(client: httpx2.Client) -> bool:
    """Tell whether the other program on the port answers with its own page."""
    try:
        return "Directory listing" in client.get("/").text
    except (httpx2.ConnectError, httpx2.ConnectTimeout):
        # Nothing listens there yet, or the other program is still starting
        return False


def written(capsys: pytest.CaptureFixture[str], text: str) -> tuple[str, str]:
    """Wait until the command has written this to stderr, and return all that it wrote by then."""
    out = err = ""
    deadline = time.monotonic() + 60
    while text not in err and time.monotonic() < deadline:
        shown = capsys.readouterr()
        out, err = out + shown.out, err + shown.err
        time.sleep(0.005)
    return out, err


def listener(port: int, v6: int | None) -> socket.socket:
    """A socket of another program on the port: every interface over IPv4, or over IPv6 with or without IPv4."""
    other = socket.socket(socket.AF_INET6 if v6 is not None else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if v6 is not None:
            other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, v6)
        other.bind(("::" if v6 is not None else "", port))
    except OSError as error:
        other.close()
        if v6 is not None:
            pytest.skip(f"This computer cannot listen on IPv6 here: {error}")
        raise
    other.listen(1)
    return other


def takes(other: socket.socket, address: str, port: int) -> None:
    """Connect the way a local user of the other program does, and see that it still takes the connection."""
    other.settimeout(30)
    with socket.create_connection((address, port), timeout=30):
        side, _ = other.accept()
        side.close()


def paused_upload(port: int) -> HTTPConnection:
    """Start an upload and stop in the middle of its body: the server waits for the rest."""
    client = HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        client.request("POST", f"{API}/session", headers=MARKER)
        answer = client.getresponse()
        cookie = answer.getheader("Set-Cookie")
        assert answer.status == 200 and cookie is not None
        cookie = cookie.partition(";")[0]
        assert cookie.partition("=")[0] == (COOKIE if port == cli.DEFAULT_PORT else f"{COOKIE}_{port}")
        answer.read()
        client.putrequest("POST", f"{API}/files")
        for name, value in (
            ("Cookie", cookie),
            ("X-Matchering", "1"),
            ("Content-Type", "multipart/form-data; boundary=example"),
            ("Content-Length", "65536"),
            ("Expect", "100-continue"),
        ):
            client.putheader(name, value)
        client.endheaders()
        assert client.sock is not None
        assert b"100 Continue" in client.sock.recv(512)
        client.send(b'--example\r\nContent-Disposition: form-data; name="file"; filename="mix.wav"\r\n\r\n')
        return client
    except BaseException:
        client.close()
        raise


def kept(folder: Path) -> dict[Path, bytes | None]:
    """Every path below a folder, with the bytes of its files."""
    return {path.relative_to(folder): path.read_bytes() if path.is_file() else None for path in folder.rglob("*")}


@pytest.fixture
def alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[SimpleNamespace]:
    """A free port and an empty temporary folder for the command, and nothing that it may start."""
    folder = tmp_path / "temp"
    folder.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = cli.Server
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setenv("MGW_PORT", str(port))
    monkeypatch.delenv("MGW_DATA_DIR", raising=False)

    def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The command started something")

    monkeypatch.setattr(webbrowser, "open_new_tab", never)
    monkeypatch.setattr(cli, "Server", never)
    yield SimpleNamespace(temp=folder, port=port, server=server)


@pytest.fixture
def command(alone: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Iterator[Command]:
    if not cli.INTERFACE.is_file():
        pytest.skip("Run npm run build in frontend to test the command")
    run = Command(alone.server, alone.port, monkeypatch)
    yield run
    if run.thread is not None and run.thread.is_alive():
        run.server.handle_exit(signal.SIGINT, None)
        run.thread.join(120)


def nothing_left(port: int) -> None:
    """The folder of the run is gone, and the port can be taken again."""
    assert not list(Path(tempfile.gettempdir()).iterdir())
    with cli._bind(port):
        pass


def test_the_package_starts_this_module_as_matchering_web() -> None:
    (command,) = entry_points(group="console_scripts", name="matchering-web")
    assert command.load() is cli.main


@pytest.mark.parametrize("columns", ["120", "33"])
def test_version_and_help_need_no_server_browser_nor_folder(
    monkeypatch: pytest.MonkeyPatch, alone: SimpleNamespace, capsys: pytest.CaptureFixture[str], columns: str
) -> None:
    monkeypatch.delenv("MGW_PORT")
    monkeypatch.setenv("COLUMNS", columns)
    assert cli._port() == 8360 == cli.DEFAULT_PORT
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])
    assert stopped.value.code == 0
    shown = capsys.readouterr()
    assert shown.out == f"matchering-web {matchering_web.__version__}\n" and shown.err == ""
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])
    assert stopped.value.code == 0
    shown = capsys.readouterr()
    # A narrow terminal wraps the lines where it wants: only the words stay
    flat = " ".join(shown.out.split())
    assert shown.err == "" and "usage: matchering-web" in flat
    assert ABOUT in flat and NO_BROWSER_HELP in flat and VARIABLES in flat
    assert not list(alone.temp.iterdir())


def test_a_worker_that_loads_the_command_again_finds_no_server_in_it(tmp_path: Path) -> None:
    """A process that masters a mix loads the module of the command again, as it does after python -m."""
    # The new process has to find the very package that these tests import
    sources = Path(matchering_web.__file__).resolve().parent.parent
    loaded = "import runpy; runpy.run_module('matchering_web.cli', run_name='__mp_main__', alter_sys=True)"
    done = subprocess.run(
        [sys.executable, "-B", "-c", loaded],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(sources)},
        capture_output=True,
        timeout=120,
        creationflags=NOWINDOW,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b""), done


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("MGW_PORT", "", "MGW_PORT must be a whole number from 1 to 65535, not ''."),
        ("MGW_PORT", "0", "MGW_PORT must be a whole number from 1 to 65535, not '0'."),
        ("MGW_PORT", "65536", "MGW_PORT must be a whole number from 1 to 65535, not '65536'."),
        ("MGW_PORT", "8360.5", "MGW_PORT must be a whole number from 1 to 65535, not '8360.5'."),
        ("MGW_MAX_FILES", "0", "MGW_MAX_FILES must be a positive whole number, not '0'"),
    ],
)
def test_a_setting_that_cannot_work_stops_the_command_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    alone: SimpleNamespace,
    name: str,
    value: str,
    message: str,
) -> None:
    monkeypatch.setenv(name, value)
    assert cli.main([]) == 1
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == f"matchering-web: {message}\n"
    assert not list(alone.temp.iterdir())


def test_a_package_without_the_cassette_stops_the_command_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], alone: SimpleNamespace
) -> None:
    monkeypatch.setattr(cli, "INTERFACE", alone.temp / "nowhere" / "index.html")
    assert cli.main([]) == 1
    shown = capsys.readouterr()
    assert shown.out == ""
    assert shown.err == "matchering-web: This copy of Matchering Web has no web interface. Install the package again.\n"
    assert not list(alone.temp.iterdir())


def test_an_empty_data_dir_uses_the_temp_folder(
    alone: SimpleNamespace, command: Command, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("MGW_DATA_DIR", "")
    command.start("--no-browser")
    assert not list(work.iterdir()) and list(alone.temp.glob(f"{cli.PREFIX}*"))
    assert command.stop() == 0
    nothing_left(command.port)


def test_a_data_folder_that_is_a_file_stops_the_command_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], alone: SimpleNamespace, tmp_path: Path
) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("A file where a folder is needed")
    monkeypatch.setenv("MGW_DATA_DIR", str(notes))
    assert cli.main([]) == 1
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err.startswith("matchering-web: The data directory cannot be used: ")
    assert notes.read_text() == "A file where a folder is needed" and not list(alone.temp.iterdir())
    with socket.socket() as again:
        again.bind(("127.0.0.1", alone.port))


def test_a_port_of_another_program_is_left_to_it(
    alone: SimpleNamespace, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    other = subprocess.Popen(
        [sys.executable, "-B", "-m", "http.server", str(alone.port), "--bind", "127.0.0.1"],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NOWINDOW,
    )
    try:
        # Every wait for an answer is short, and the question comes again: a slow start of the helper is no failure
        with httpx2.Client(base_url=f"http://127.0.0.1:{alone.port}", trust_env=False, timeout=5) as client:

            def answering() -> bool:
                assert other.poll() is None, f"The helper server ended with {other.returncode}"
                return listing(client)

            until(answering, 120)
            assert cli.main([]) == 1
            shown = capsys.readouterr()
            assert shown.out == "" and shown.err == f"matchering-web: Port {alone.port} is already in use. {BUSY}\n"
            # The other program is still there, with its own page
            assert listing(client)
        assert not list(alone.temp.iterdir())
    finally:
        other.terminate()
        other.wait(60)


@pytest.mark.parametrize("v6", [None, 0], ids=["ipv4", "ipv4 and ipv6"])
def test_a_port_in_use_on_every_interface_is_left_to_that_program(
    alone: SimpleNamespace, capsys: pytest.CaptureFixture[str], v6: int | None
) -> None:
    other = listener(alone.port, v6)
    try:
        assert cli.main([]) == 1
        # No page was announced, and no browser was asked to open one
        assert capsys.readouterr() == ("", f"matchering-web: Port {alone.port} is already in use. {BUSY}\n")
        takes(other, "127.0.0.1", alone.port)
        assert not list(alone.temp.iterdir())
    finally:
        other.close()


def test_a_listener_for_ipv6_alone_leaves_the_port_to_the_command(command: Command) -> None:
    """The command speaks IPv4 only, so a program on the same number for IPv6 alone is no neighbour."""
    other = listener(command.port, 1)
    try:
        command.start("--no-browser")
        with command.client() as client:
            assert client.get("/").status_code == 200
        assert command.stop() == 0
        takes(other, "::1", command.port)
    finally:
        other.close()


def test_without_dual_stack_ipv6_the_command_asks_only_ipv4(
    alone: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "has_dualstack_ipv6", lambda: False)
    with patch.object(cli, "_taken_by_both") as probe, cli._bind(alone.port):
        probe.assert_not_called()


@pytest.mark.parametrize("failure", ["made", "bound"])
def test_where_no_socket_takes_ipv6_the_command_takes_its_port_all_the_same(
    alone: SimpleNamespace, failure: str
) -> None:
    """IPv6 may be switched off on a computer: that is nobody's port, and no reason to refuse it."""
    real = socket.socket

    class Nowhere(real):
        def bind(self, address: Any) -> None:
            raise OSError(10049, "Cannot assign requested address")

    def made(family: int = socket.AF_UNSPEC, *args: Any, **kwargs: Any) -> socket.socket:
        if family == socket.AF_INET6:
            if failure == "made":
                raise OSError(10047, "Address family not supported by the protocol family")
            return Nowhere(family, *args, **kwargs)
        return real(family, *args, **kwargs)

    with patch("socket.socket", made), cli._bind(alone.port):
        pass


def test_the_command_opens_its_ready_address_once_and_answers_while_the_browser_opens(
    command: Command, capsys: pytest.CaptureFixture[str]
) -> None:
    browser = Held()
    command.start(browser=browser)
    assert browser.entered.wait(60), "Nothing asked the browser to open the page"
    with command.client() as client:
        page = client.get(browser.addresses[0])
        assert client.get("/ui.json").json()["installation"] == "python"
    assert page.status_code == 200 and '<html lang="en">' in page.text
    # The page came while the browser was still busy opening: nothing waits for it
    assert not browser.done.is_set()
    browser.release.set()
    assert command.stop() == 0
    assert browser.addresses == [command.address] and command.opened == []
    assert capsys.readouterr().out == OPENING.format(address=command.address)


def test_no_browser_prints_the_address_and_opens_nothing(command: Command, capsys: pytest.CaptureFixture[str]) -> None:
    command.start("--no-browser")
    with command.client() as client:
        assert client.get("/").status_code == 200
    assert command.stop() == 0
    shown = capsys.readouterr()
    assert shown.out == OPENING.format(address=command.address) and shown.err == ""
    assert command.opened == []


@pytest.mark.parametrize(
    "broken", [False, webbrowser.Error("could not locate runnable browser")], ids=["refuses", "fails"]
)
def test_a_browser_that_cannot_open_leaves_the_address_and_the_server(
    command: Command, capsys: pytest.CaptureFixture[str], broken: Any
) -> None:
    asked: list[str] = []

    def open_it(address: str) -> bool:
        asked.append(address)
        if isinstance(broken, BaseException):
            raise broken
        return broken

    command.start(browser=open_it)
    out, err = written(capsys, "could not be opened")
    with command.client() as client:
        assert client.get("/").status_code == 200
    assert asked == [command.address] and command.stop() == 0
    assert err == NO_BROWSER.format(address=command.address)
    assert out == OPENING.format(address=command.address) and capsys.readouterr() == ("", "")


def test_a_ctrl_c_before_the_page_is_ready_opens_nothing(command: Command, capsys: pytest.CaptureFixture[str]) -> None:
    command.at_once = True
    command.launch()
    assert command.ended.wait(120) and command.code == 0
    assert command.opened == [] and capsys.readouterr().out == ""
    nothing_left(command.port)


def test_a_ctrl_c_that_uvicorn_hands_over_at_the_end_ends_the_run_well(
    command: Command, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def replayed(server: cli.Server, sockets: list[socket.socket] | None = None) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.Server, "run", replayed)
    assert cli.main(["--no-browser"]) == 0
    assert capsys.readouterr().out == ""
    nothing_left(command.port)


def test_a_server_that_uvicorn_gives_up_on_ends_with_a_message(
    command: Command, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def given_up(server: cli.Server, sockets: list[socket.socket] | None = None) -> None:
        raise SystemExit(3)

    monkeypatch.setattr(cli.Server, "run", given_up)
    assert cli.main(["--no-browser"]) == 1
    assert capsys.readouterr().err == GAVE_UP
    nothing_left(command.port)


@pytest.mark.parametrize("presses", [1, 2], ids=["once", "twice"])
def test_ctrl_c_while_a_mix_is_mastered_stops_its_worker_and_frees_the_port_and_the_folder(
    command: Command, presses: int, caplog: pytest.LogCaptureFixture
) -> None:
    command.start("--no-browser")
    jobs = command.app.state.jobs
    with command.client() as client:
        api = Api(cast("TestClient", client))
        mix, reference = api.upload("mix.wav", wav_bytes(4, seed=1)), api.upload("reference.wav", wav_bytes(4, seed=2))
        api.start(mix["file_id"], reference["file_id"])
        until(lambda: jobs.process is not None and jobs.process.is_alive(), 120)
        worker = jobs.process
        assert command.stop(presses) == 0
    assert not worker.is_alive() and multiprocessing.active_children() == []
    nothing_left(command.port)
    # Also a second Ctrl+C ends the application in order, not by a task that was cancelled
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("presses", [1, 2], ids=["once", "twice"])
def test_ctrl_c_with_an_upload_that_never_ends_still_stops_the_command(
    command: Command, presses: int, caplog: pytest.LogCaptureFixture
) -> None:
    """A client that stopped sending is no reason to wait: its request is cut after a moment."""
    command.start("--no-browser")
    held = paused_upload(command.port)
    try:
        assert command.stop(presses, within=10) == 0
    finally:
        held.close()
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []
    nothing_left(command.port)


def test_ctrl_c_stops_with_a_paused_download(command: Command, caplog: pytest.LogCaptureFixture) -> None:
    command.start("--no-browser")
    with command.client() as client:
        api = Api(cast("TestClient", client))
        mix = api.upload("mix.wav", wav_bytes(8, seed=1, channels=2))
        ref = api.upload("reference.wav", wav_bytes(4, seed=2))
        job = api.start(mix["file_id"], ref["file_id"])
        [item] = api.settled(job["job_id"])["items"]
        ((name, token),) = client.cookies.items()
    # Read the header and leave the rest of the WAV waiting for a slow client
    reader = HTTPConnection("127.0.0.1", command.port, timeout=30)
    try:
        reader.sock = socket.socket()
        reader.sock.settimeout(30)
        reader.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        reader.sock.connect(("127.0.0.1", command.port))
        reader.request("GET", item["wav24"], headers={"Cookie": f"{name}={token}"})
        with reader.getresponse() as response:
            assert response.status == 200 and response.read(4) == b"RIFF"
            assert command.stop(within=8) == 0
    finally:
        reader.close()
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []
    nothing_left(command.port)


@pytest.mark.parametrize("second", ["no second", "at once", "while the application stops"])
def test_ctrl_c_ends_the_application_once(command: Command, monkeypatch: pytest.MonkeyPatch, second: str) -> None:
    asked: list[LifespanOn] = []
    stopping, release = threading.Event(), threading.Event()
    shutdown = LifespanOn.shutdown

    async def counted(lifespan: LifespanOn) -> None:
        asked.append(lifespan)
        await shutdown(lifespan)

    monkeypatch.setattr(LifespanOn, "shutdown", counted)
    command.start("--no-browser")
    # The application stops its queue first: this stop waits until the test lets it go on
    stop = command.app.state.jobs.stop

    def held() -> None:
        stopping.set()
        release.wait(60)
        stop()

    monkeypatch.setattr(command.app.state.jobs, "stop", held)
    command.server.handle_exit(signal.SIGINT, None)
    if second == "while the application stops":
        assert stopping.wait(60), "The application never began to stop"
    if second != "no second":
        command.server.handle_exit(signal.SIGINT, None)
    release.set()
    assert command.ended.wait(120) and command.code == 0
    assert len(asked) == 1
    nothing_left(command.port)


@pytest.mark.parametrize("value", ["auto", "4"])
def test_the_concurrency_of_another_application_changes_nothing(
    command: Command, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("WEB_CONCURRENCY", value)
    command.start("--no-browser")
    assert len(command.servers) == 1
    with command.client() as client:
        assert client.get("/").status_code == 200
    assert command.stop() == 0


@pytest.mark.parametrize("address", ["192.168.1.10:8360", "not a valid host"])
def test_the_settings_of_a_container_change_nothing_for_the_command(
    command: Command, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """This computer alone, whatever a Matchering Box is set to allow."""
    monkeypatch.setenv("MGW_HOST", "0.0.0.0")
    monkeypatch.setenv("MGW_ALLOWED_HOST", address)
    bound: list[str] = []
    real = cli._bind

    def spy(port: int, host: str = cli.HOST) -> socket.socket:
        bound.append(host)
        return real(port, host)

    monkeypatch.setattr(cli, "_bind", spy)
    command.start("--no-browser")
    assert bound == ["127.0.0.1"]
    with command.client() as client:
        refused = client.post(f"{API}/session", headers={**MARKER, "Host": "192.168.1.10:8360"})
        assert refused.status_code == 400 and "192.168.1.10" not in refused.text
        assert client.post(f"{API}/session", headers=MARKER).status_code == 200
    assert command.stop() == 0


@pytest.mark.parametrize("made", ["matchering_web.app.create_app", "uvicorn.Config"])
def test_an_error_while_the_app_is_made_frees_the_port_and_the_folder(
    command: Command, monkeypatch: pytest.MonkeyPatch, made: str
) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("Made nothing")

    monkeypatch.setattr(made, broken)
    with pytest.raises(RuntimeError, match="Made nothing"):
        cli.main(["--no-browser"])
    nothing_left(command.port)


def test_the_next_run_takes_the_same_port_and_leaves_what_it_did_not_make(
    command: Command, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    (data / "files" / "old").mkdir(parents=True)
    (data / "files" / "old.wav").write_bytes(b"Left by a run that never ended well")
    (data / "files" / "old" / "target.wav").write_bytes(b"An old job")
    (data / "jobs" / "matchering-web-0.1.0").mkdir(parents=True)
    (data / "jobs" / "matchering-web-0.1.0" / "result.wav").write_bytes(b"Left by version 0.1")
    (data / "notes.txt").write_text("Not ours")
    before = kept(data)
    monkeypatch.setenv("MGW_DATA_DIR", str(data))
    command.start("--no-browser")
    with command.client() as client:
        api = Api(cast("TestClient", client))
        mix = api.upload("mix.wav", wav_bytes(4, seed=1, channels=2))
        ((name, token),) = client.cookies.items()
    # Everything of a run lies in one folder of its own inside the data folder
    own = [path.name for path in data.iterdir() if path.name.startswith(cli.PREFIX)]
    made = set(kept(data)) - set(before)
    assert len(own) == 1 and made and {path.parts[0] for path in made} == set(own)
    assert command.stop() == 0
    assert kept(data) == before
    mix_bytes, reference_bytes = wav_bytes(4, seed=1, channels=2), wav_bytes(4, seed=2, channels=2)
    command.start("--no-browser")
    with command.client() as client:
        assert client.get("/").status_code == 200
        # The cookie of the last run opens a new session, not the old one
        client.cookies.set(name, token)
        answer = client.post(f"{API}/session", headers=MARKER)
        assert answer.status_code == 200 and answer.json()["created"] is True
        api = Api(cast("TestClient", client))
        mix, reference = api.upload("mix.wav", mix_bytes), api.upload("reference.wav", reference_bytes)
        accepted = api.start(mix["file_id"], reference["file_id"])
        [item] = api.settled(accepted["job_id"])["items"]
        assert item["state"] == "done"
        masters, _ = master_directly(tmp_path / "direct", mix_bytes, reference_bytes)
        for kind, expected in masters.items():
            assert_download(client.get(item[kind]), expected, kind)
    assert command.stop() == 0
    assert kept(data) == before
    with cli._bind(command.port):
        pass


def test_a_file_named_files_in_the_data_folder_is_no_obstacle(
    command: Command, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The storage wants a folder named files of its own: one folder per run keeps it away from what is there."""
    data = tmp_path / "data"
    data.mkdir()
    note = b"Only a file, and not ours"
    (data / "files").write_bytes(note)
    monkeypatch.setenv("MGW_DATA_DIR", str(data))
    command.start("--no-browser")
    with command.client() as client:
        api = Api(cast("TestClient", client))
        mix = api.upload("mix.wav", wav_bytes(4, seed=1))
    assert mix["file_id"] and command.stop() == 0
    assert [path.relative_to(data) for path in data.rglob("*")] == [Path("files")]
    assert (data / "files").read_bytes() == note and capsys.readouterr().err == ""


def test_a_data_folder_that_does_not_exist_yet_is_made_and_left_empty(
    command: Command, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = tmp_path / "somewhere" / "data"
    monkeypatch.setenv("MGW_DATA_DIR", str(data))
    command.start("--no-browser")
    with command.client() as client:
        assert client.get("/").status_code == 200
    assert [path.name.startswith(cli.PREFIX) for path in data.iterdir()] == [True]
    assert command.stop() == 0
    assert data.is_dir() and not list(data.iterdir())


@pytest.mark.parametrize("name", ["master", "analyze", "measure"])
def test_a_step_called_directly_leaves_ctrl_c_to_its_caller(name: str, tmp_path: Path) -> None:
    """Tests call the steps in their own process, where Ctrl+C has to keep stopping pytest."""
    sent: list[tuple[str, object]] = []
    sender = cast("PipeEnd", SimpleNamespace(send=sent.append, close=lambda: None))
    missing = str(tmp_path / "missing.wav")
    steps: dict[str, tuple[Callable[..., None], Any]] = {
        "master": (master, Task(missing, missing, None, (), missing, missing, missing, missing)),
        "analyze": (analyze, Analysis((), missing)),
        "measure": (measure, Measurement(missing, missing)),
    }
    step, task = steps[name]
    before = signal.getsignal(signal.SIGINT)
    step(task, sender)
    assert sent and signal.getsignal(signal.SIGINT) == before
    mg.log()


def test_the_process_of_a_step_ignores_ctrl_c_from_its_first_line(handler: Callable[..., None]) -> None:
    """Ctrl+C reaches every process of the terminal: a worker that answered it would end with a traceback."""
    jobs = JobManager(cast("Storage", None), "")
    job = cast("Job", SimpleNamespace(process=None, cancel_requested=False))
    receiver, process = jobs._start(handler, Analysis((), ""), job)
    try:
        assert receiver.poll(120), "The process of the step said nothing"
        assert receiver.recv() == ("seen", True)
        process.join(120)
        assert process.exitcode == 0
    finally:
        receiver.close()
        if process.is_alive():
            process.terminate()
            process.join(60)
    assert multiprocessing.active_children() == []


def test_large_upload_uses_the_run_folder_and_restores_tempdir(
    command: Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "custom"
    monkeypatch.setenv("MGW_DATA_DIR", str(data))
    original = tempfile.tempdir
    command.start("--no-browser")
    (folder,) = data.glob(f"{cli.PREFIX}*")
    with command.client() as client:
        api = Api(cast("TestClient", client))
        real = tempfile.TemporaryFile
        opened: list[Path] = []

        def track(*args: Any, **kwargs: Any) -> Any:
            opened.append(Path(kwargs.get("dir") or tempfile.gettempdir()))
            return real(*args, **kwargs)

        monkeypatch.setattr(tempfile, "TemporaryFile", track)
        api.upload("large.wav", wav_bytes(8, seed=1, channels=2, subtype="FLOAT"))
        assert opened == [folder]
    assert command.stop() == 0
    assert tempfile.tempdir == original and not folder.exists()
