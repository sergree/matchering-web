# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Clean up the Docker volume without claiming files that belong to other applications."""

import contextlib
import errno
import logging
import os
import re
import shutil
import sqlite3
import stat
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

LOCK = "matchering-web.lock"
# storage.new_id() generates 32 random bytes, or 43 characters in unpadded URL-safe base64.
UPLOAD = re.compile(r"[A-Za-z0-9_-]{43}(?:\.part)?")
JOB = re.compile(r"[A-Za-z0-9_-]{43}")
SPOOL = "spool"
# Where Matchering Web 1.0 writes: uploads, job folders, and what the multipart parser spools while a file arrives
OWN = ("files", "jobs", SPOOL)
OLD_DATABASE = "db.sqlite3"
OLD_MEDIA = "media"
# The tables of Matchering Web 0.1.x: the uploads, and the columns of a session that name a file under media
OLD_TABLES = {"django_migrations", "mgw_back_mgfile", "mgw_back_mgsession", "mgw_back_mgwarning"}
OLD_RESULTS = ("result16", "result24", "preview_target", "preview_result")
# Errors that mean another server holds the lock; the rest mean that the file system cannot lock at all
TAKEN = frozenset({errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK, getattr(errno, "EDEADLOCK", 0)})
MIB = 1024 * 1024


class Taken(Exception):
    """Another server holds the data folder."""


def hold(folder: str) -> int | None:
    """Take the data folder for this server alone, and keep it until the process ends.

    The lock goes with the process: when that one dies, the operating system lets go of it. Raise Taken
    when another server has the folder, and OSError when the folder or its lock file cannot be made.
    Return None on a file system that cannot lock: then nobody can tell who else is alive.
    """
    # Only a directory we created has our lock. Never adopt an existing directory by creating a lock in it.
    path = os.path.join(folder, LOCK)
    try:
        os.makedirs(folder, mode=0o700)
    except FileExistsError:
        if os.path.islink(folder) or not os.path.isdir(folder) or not os.path.isfile(path):
            raise
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size:
            raise
        flags = os.O_RDWR
    else:
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL
    handle = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        _lock(handle)
    except OSError as error:
        os.close(handle)
        if error.errno in TAKEN:
            raise Taken(folder) from error
        logger.warning("The data folder cannot be locked on this file system (%s), so what lies in it is left", error)
        return None
    return handle


def _lock(handle: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def leftovers(folder: str) -> int:
    """Under the volume lock, remove only uploads and jobs with server-generated IDs.

    Linux unlinks temporary uploads as soon as it opens them. Other files in the spool can stay.
    """
    freed = 0
    for name in ("files", "jobs"):
        own = os.path.join(folder, name)
        if os.path.islink(own) or not os.path.isdir(own):
            continue
        for entry in list(os.scandir(own)):
            if name == "files":
                known = UPLOAD.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
            else:
                known = JOB.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)
            if not known:
                logger.warning("Left %s in place: unrecognized entry", entry.path)
                continue
            size = _size(entry.path)
            try:
                _remove(entry.path)
            except OSError as error:
                logger.warning("Left %s in place: it could not be removed (%s)", entry.path, error)
            else:
                freed += size
    if freed:
        logger.info("Removed %.2f MiB that earlier runs left in %s", freed / MIB, folder)
    return freed


def old(folder: str) -> None:
    """Remove files identified by a clean 0.1.x database. Leave anything uncertain for the owner."""
    database = os.path.join(folder, OLD_DATABASE)
    media = os.path.join(folder, OLD_MEDIA)
    if not os.path.lexists(database):
        if os.path.lexists(media):
            logger.warning("Left %s in place: no database of Matchering Web 0.1 identifies its files", media)
        return
    try:
        if os.path.islink(media) or (os.path.lexists(media) and not os.path.isdir(media)):
            raise ValueError("unexpected media directory")
        named = _named(database)
    except (sqlite3.Error, OSError, ValueError) as error:
        logger.warning(
            "Left %s in place: it cannot be read as the database of Matchering Web 0.1 (%s)", database, error
        )
        return
    gone = kept = freed = 0
    for name in sorted(named):
        path = os.path.join(media, name)
        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode):
                raise OSError("not a regular file under media")
            os.remove(path)
            freed += info.st_size
            gone += 1
        except FileNotFoundError:
            continue
        except OSError as error:
            kept += 1
            logger.warning("Left %s in place: it could not be removed (%s)", path, error)
    if kept:
        logger.warning("Left %s in place: %d of the files it names could not be removed", database, kept)
        return
    try:
        os.remove(database)
    except OSError as error:
        logger.warning("Left %s in place: it could not be removed (%s)", database, error)
        return
    with contextlib.suppress(OSError):
        os.rmdir(media)
    logger.info("Removed %d files of Matchering Web 0.1 (%.2f MiB) and its database from %s", gone, freed / MIB, folder)


def _named(database: str) -> set[str]:
    """Read the plain file names 0.1.x stored directly under media, without writing to SQLite."""
    info = os.lstat(database)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("unexpected database file")
    # Even opening a hot journal can trigger recovery. Leave it to the old application.
    if any(os.path.lexists(database + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("SQLite journal present")
    uri = Path(os.path.abspath(database)).as_uri()
    with contextlib.closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as connection:
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables - {"sqlite_sequence"} != OLD_TABLES:
            raise ValueError("unexpected tables")
        if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("damaged database")
        named = {name for (name,) in connection.execute("SELECT file FROM mgw_back_mgfile")}
        for column in OLD_RESULTS:
            named.update(name for (name,) in connection.execute(f"SELECT {column} FROM mgw_back_mgsession"))
    named.difference_update({None, ""})
    for name in named:
        if not isinstance(name, str) or name in (".", "..") or any(char in name for char in "/\\:\x00"):
            raise ValueError("unexpected file name in media")
    return named


def _size(path: str) -> int:
    """How many bytes a path holds, links not followed; 0 where nothing can be found out."""
    try:
        if os.path.islink(path) or not os.path.isdir(path):
            return os.lstat(path).st_size
        total = 0
        for root, _, files in os.walk(path, followlinks=False):
            for name in files:
                total += os.lstat(os.path.join(root, name)).st_size
        return total
    except OSError:
        return 0


def _remove(path: str) -> None:
    if os.path.islink(path) or not os.path.isdir(path):
        os.remove(path)
    else:
        shutil.rmtree(path)
