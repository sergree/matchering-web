# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Run one Matchering Web server in Docker. Prepare its data directory before accepting requests."""

import errno
import logging
import os
import socket
import sys
import tempfile
from dataclasses import replace

from . import LOG_FORMAT
from .app import create_app
from .cli import BAD_PORT, _bind, _fail, _port, _serve
from .settings import Settings
from .sweep import OLD_DATABASE, OWN, SPOOL, Taken, hold, leftovers, old

USER = "matchering"
HOST = "0.0.0.0"
# Keep the cache separate from anything already on the volume, including a previous installation of 0.1.x
CACHE = "matchering-web"


def main() -> int:
    """Run Matchering Web for a container, and return the exit code."""
    logging.basicConfig(format=LOG_FORMAT)
    logging.getLogger("matchering_web").setLevel(logging.INFO)
    try:
        settings = Settings.from_env()
    except ValueError as error:
        return _fail(str(error))
    host = os.environ.get("MGW_HOST") or HOST
    port = _port()
    if port is None:
        return _fail(BAD_PORT.format(os.environ["MGW_PORT"]))
    volume = settings.data_dir
    folder = os.path.abspath(os.path.join(volume, CACHE))
    held = None
    try:
        try:
            held = hold(folder)
            migration_uid = _run_as_user(volume, folder, held)
            _prepare(folder)
        except Taken:
            return _fail(
                f"Another Matchering Web is using {volume}. Stop it first, or give this one a volume of its own."
            )
        except OSError as error:
            return _fail(_unusable(folder, error))
        try:
            sock = _bind(port, host)
        except OSError as error:
            if isinstance(error, socket.gaierror) or error.errno == errno.EADDRNOTAVAIL:
                return _fail(f"MGW_HOST must be an address of this container, not {host!r}.")
            if error.errno == errno.EADDRINUSE:
                return _fail(f"Port {port} is already in use. Set MGW_PORT to another port.")
            return _fail(f"Cannot bind to {host}:{port}: {error}")
        with sock:
            app = create_app(replace(settings, data_dir=folder), installation="docker")
            if held is not None:
                try:
                    _clean(volume, folder, migration_uid)
                except OSError as error:
                    return _fail(_unusable(folder, error))
            return _serve(app, sock, lambda: _announce(host, port, settings.allowed_host))
    finally:
        if held is not None:
            os.close(held)


def _run_as_user(volume: str, folder: str, held: int | None) -> int | None:
    """Check the cache and bind the socket as the server user, even on a volume from 0.1.x."""
    if sys.platform == "win32" or os.geteuid() != 0:
        return None
    import pwd

    record = pwd.getpwnam(USER)
    if held is not None:
        os.fchown(held, record.pw_uid, record.pw_gid)
    os.chown(folder, record.pw_uid, record.pw_gid, follow_symlinks=False)
    os.setgroups([])
    os.setgid(record.pw_gid)
    os.environ["HOME"] = record.pw_dir
    if held is not None and os.path.lexists(os.path.join(volume, OLD_DATABASE)):
        # Only the old image's root-owned database and media may still need root
        os.seteuid(record.pw_uid)
        return record.pw_uid
    os.setuid(record.pw_uid)
    return None


def _clean(volume: str, folder: str, migration_uid: int | None) -> None:
    """Clean under the lock only after the new cache, socket and app are ready."""
    if sys.platform == "win32" or migration_uid is None:
        old(volume)
    else:
        os.seteuid(0)
        try:
            old(volume)
        finally:
            os.setuid(migration_uid)
    leftovers(folder)


def _prepare(folder: str) -> None:
    """Check all three directories and keep multipart uploads on the volume, even if tempfile cached /tmp."""
    for name in OWN:
        path = os.path.join(folder, name)
        if os.path.islink(path):
            raise FileExistsError(errno.EEXIST, "Unexpected link", path)
        os.makedirs(path, exist_ok=True)
        handle, probe = tempfile.mkstemp(prefix="check-", dir=path)
        os.close(handle)
        os.remove(probe)
    spool = os.path.join(folder, SPOOL)
    os.environ["TMPDIR"] = spool
    tempfile.tempdir = spool


def _unusable(folder: str, error: OSError) -> str:
    """Say why the data folder cannot be used, in words that help whoever runs the container."""
    if error.errno in (errno.EACCES, errno.EPERM):
        return (
            f"Matchering Web cannot write to {folder}: it belongs to another user. "
            "Start the container as root, which lets it prepare the volume."
        )
    if error.errno == errno.EROFS:
        return f"Matchering Web cannot write to {folder}: the volume is read-only."
    if error.errno == errno.EEXIST:
        return f"Matchering Web needs a private folder at {folder}. Choose another data directory."
    return f"The data folder {folder} cannot be used: {error}"


def _announce(host: str, port: int, allowed_host: str | None) -> None:
    """Say that the server is ready, and where its page is."""
    address = "127.0.0.1" if host == HOST else host
    print(f"Matchering Web is at http://{address}:{port}/", flush=True)
    if allowed_host is not None:
        print(f"Devices on your network can open http://{allowed_host}/", flush=True)


if __name__ == "__main__":
    sys.exit(main())
