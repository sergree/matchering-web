# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The `matchering-web` command: one server on this computer, with its page opened in the browser."""

import argparse
import asyncio
import errno
import os
import shutil
import socket
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import uvicorn

from . import DEFAULT_PORT, __version__

if TYPE_CHECKING:
    from starlette.types import ASGIApp

HOST = "127.0.0.1"
PREFIX = "matchering-web-"
# Seconds that a request still in progress may take to end after Ctrl+C
GRACE = 2.0
# The cassette, as the package ships it next to this file
INTERFACE = Path(__file__).with_name("static") / "index.html"


class Server(uvicorn.Server):
    """Say once that the app is ready, and stop in order even with a request still in progress."""

    def __init__(self, config: uvicorn.Config, ready: Callable[[], None]) -> None:
        super().__init__(config)
        self.ready = ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and not self.should_exit:
            self.ready()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # A request that is still busy is cut shortly: the server is stopping, and it may not keep the terminal
        cutting = asyncio.get_running_loop().call_later(GRACE, self._cut)
        try:
            await super().shutdown(sockets)
            if self.server_state.tasks:
                # A second Ctrl+C makes Uvicorn leave the requests to asyncio, which ends them with a traceback
                await asyncio.wait(list(self.server_state.tasks), timeout=GRACE + 1)
        finally:
            cutting.cancel()
        if not self.lifespan.shutdown_event.is_set():
            # A second Ctrl+C makes Uvicorn skip the application: it ends in order here all the same
            await self.lifespan.shutdown()

    def _cut(self) -> None:
        """Close every connection that is still open, which ends the requests on them."""
        for connection in list(self.server_state.connections):
            connection.transport.abort()


def main(argv: Sequence[str] | None = None) -> int:
    """Run Matchering Web and return the exit code."""
    args = _parser().parse_args(argv)
    port = _port()
    if port is None:
        return _fail(BAD_PORT.format(os.environ["MGW_PORT"]))
    from .app import create_app
    from .settings import Settings

    try:
        settings = Settings.from_env(local_only=True)
    except ValueError as error:
        return _fail(str(error))
    if not INTERFACE.is_file():
        return _fail("This copy of Matchering Web has no web interface. Install the package again.")
    try:
        sock = _bind(port)
    except OSError:
        return _fail(f"Port {port} is already in use. Close the program that uses it, or set MGW_PORT to another port.")
    try:
        folder = _place(os.environ.get("MGW_DATA_DIR"))
    except OSError as error:
        sock.close()
        return _fail(f"The data directory cannot be used: {error}")
    previous_tempdir = tempfile.tempdir
    try:
        # The multipart parser may spill an upload to disk before the app sees it
        if os.environ.get("MGW_DATA_DIR"):
            tempfile.tempdir = os.path.abspath(folder)
        # This computer alone, whatever a Matchering Box is set to allow
        app = create_app(replace(settings, data_dir=folder), installation="python")
        address = f"http://{HOST}:{port}/"
        return _serve(app, sock, lambda: _announce(address, None if args.no_browser else webbrowser.open_new_tab))
    finally:
        tempfile.tempdir = previous_tempdir
        sock.close()
        shutil.rmtree(folder, ignore_errors=True)


def _serve(app: "ASGIApp", sock: socket.socket, ready: Callable[[], None]) -> int:
    """Run one server on a socket that is bound already, and return the code the command ends with."""
    # One server, whatever WEB_CONCURRENCY says. Uvicorn gets no log setup of its own, so it reports through
    # the application: that shows warnings and errors, and no line per request.
    # On Windows a filtered loopback connection can make ProactorEventLoop fail in socket.shutdown()
    # before it detaches the client. Uvicorn would then wait forever on Ctrl+C.
    loop = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"
    try:
        Server(uvicorn.Config(app, log_config=None, workers=1, loop=loop), ready).run(sockets=[sock])
    except KeyboardInterrupt:
        # Uvicorn has answered Ctrl+C, and replays it when it is over
        return 0
    except SystemExit:
        # Uvicorn gives up when the application does not start
        return _fail("Matchering Web could not start. The messages above say why.")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="matchering-web",
        description="Run Matchering Web locally and open it in your browser.",
        epilog=(
            f"Set MGW_PORT to change the default port ({DEFAULT_PORT}). "
            "Set MGW_DATA_DIR to choose where to store temporary files. Press Ctrl+C to stop."
        ),
    )
    parser.add_argument("--version", action="version", version=f"matchering-web {__version__}")
    parser.add_argument("--no-browser", action="store_true", help="print the address without opening a browser")
    return parser


BAD_PORT = "MGW_PORT must be a whole number from 1 to 65535, not {!r}."


def _port() -> int | None:
    """Return the configured port, or None if MGW_PORT is invalid."""
    value = os.environ.get("MGW_PORT")
    if value is None:
        return DEFAULT_PORT
    try:
        number = int(value)
    except ValueError:
        return None
    return number if 1 <= number <= 65535 else None


def _bind(port: int, host: str = HOST) -> socket.socket:
    """Take the port on this computer alone, or raise when another program has it.

    Another host than the local address takes the port as it comes: what listens on every interface holds it.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        # Connections of the last run may still be closing on the port
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        if host == HOST and sys.platform == "win32":
            # Windows lets this server take the local address of a program that listens on every interface
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as every:
                every.bind(("", port))
            if socket.has_dualstack_ipv6():
                _taken_by_both(port)
    except OSError:
        sock.close()
        raise
    return sock


def _taken_by_both(port: int) -> None:
    """Raise when a program listens on this port for IPv4 and IPv6 through one socket."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as every:
            # As a program on every interface listens: for both address families
            every.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            every.bind(("::", port))
    except OSError as error:
        # Where IPv6 cannot be bound at all, nothing listens for both
        if error.errno == errno.EADDRINUSE:
            raise


def _place(given: str | None) -> str:
    """Make the folder of this run: inside the one that MGW_DATA_DIR names, or among the temporary ones."""
    if given:
        os.makedirs(given, exist_ok=True)
    return tempfile.mkdtemp(prefix=PREFIX, dir=given or None)


def _announce(address: str, browser: Callable[[str], object] | None) -> None:
    print(f"Matchering Web is at {address}\nPress Ctrl+C to stop it.", flush=True)
    if browser is not None:
        # A browser can take its time, or the whole terminal, while the server has to keep answering
        threading.Thread(target=_open, args=(address, browser), daemon=True).start()


def _open(address: str, browser: Callable[[str], object]) -> None:
    try:
        opened = browser(address)
    except Exception:
        # A browser that cannot start is no reason to stop the server
        opened = False
    if not opened:
        print(f"The browser could not be opened. Enter {address} in your browser.", file=sys.stderr, flush=True)


def _fail(message: str) -> int:
    print(f"matchering-web: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
