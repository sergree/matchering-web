# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""What a server removes from a data folder that earlier runs used, and what it leaves alone."""

import errno
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import matchering_web
from matchering_web import sweep

UPLOAD = "a" * 43
PART = "b" * 43 + ".part"
JOB = "c" * 43

OLD_SCHEMA = """
CREATE TABLE django_migrations (id integer primary key, app text, name text, applied datetime);
CREATE TABLE mgw_back_mgfile (id integer primary key, created datetime, used datetime, file varchar(255), title varchar(100));
CREATE TABLE mgw_back_mgsession (
    id integer primary key, code integer, token varchar(32), target_id integer, reference_id integer,
    result16 varchar(255), result24 varchar(255), preview_target varchar(255), preview_result varchar(255)
);
CREATE TABLE mgw_back_mgwarning (id integer primary key, code integer, session_id integer);
"""
NOTE = b"thank you for the music "
MIB = 1024 * 1024
# One process that takes the data folder and keeps it until it is killed
HOLDER = """
import sys, time
from matchering_web import sweep
handle = sweep.hold(sys.argv[1])
assert handle is not None
sys.stdout.write("held\\n")
sys.stdout.flush()
time.sleep(120)
"""


def old_volume(
    folder: Path, media: dict[str, bytes], uploads: list[str], results: list[tuple[str, str, str, str]]
) -> None:
    """A data folder as Matchering Web 0.1.x leaves it: its database, and files under media that its rows name."""
    (folder / "media").mkdir(parents=True, exist_ok=True)
    for name, data in media.items():
        path = folder / "media" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    with closing(sqlite3.connect(folder / "db.sqlite3")) as database:
        database.executescript(OLD_SCHEMA)
        database.executemany(
            "INSERT INTO mgw_back_mgfile (file, title) VALUES (?, ?)", [(name, "t") for name in uploads]
        )
        database.executemany(
            "INSERT INTO mgw_back_mgsession (result16, result24, preview_target, preview_result) VALUES (?, ?, ?, ?)",
            results,
        )
        database.commit()


def names(folder: Path) -> set[str]:
    """Every path below a folder, relative to it."""
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*")}


def link(target: Path, path: Path, folder: bool = False) -> None:
    try:
        os.symlink(target, path, target_is_directory=folder)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"This computer makes no links here: {error}")


@pytest.fixture(autouse=True)
def heard(caplog: pytest.LogCaptureFixture) -> None:
    """The sweep reports in the log of the server, down to what it removed."""
    caplog.set_level("INFO", logger="matchering_web")


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    """A data folder with leftovers of both versions, and files of the user beside them."""
    data = tmp_path / "data"
    for name in (f"files/{UPLOAD}", f"files/{PART}", f"jobs/{JOB}/01/master-16.wav"):
        path = data / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(NOTE * 1000)
    (data / "spool").mkdir()
    (data / "matchering-web.lock").write_bytes(b"")
    (data / "my-notes.txt").write_bytes(b"mine, not yours")
    old_volume(
        data,
        {"mix.wav": NOTE * 3000, "Matchering_16bit_Mix_a1B2.wav": NOTE * 2000, "notes.txt": NOTE, "keep.wav": NOTE},
        ["mix.wav"],
        [("Matchering_16bit_Mix_a1B2.wav", "", "", "")],
    )
    for name in ("my-notes.txt", "files-old/upload-1", "jobs.bak", "spool2/x", "media2/mix.wav"):
        path = tmp_path / "beside" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"theirs")
    return data


# The leftovers of 1.0


def test_leftovers_remove_what_earlier_runs_left_in_the_own_folders_and_nothing_beside(
    volume: Path, caplog: pytest.LogCaptureFixture
) -> None:
    beside = volume.parent / "beside"
    before = names(beside)
    freed = sweep.leftovers(str(volume))
    assert freed == 3 * len(NOTE * 1000)
    assert names(volume) == {
        "files",
        "jobs",
        "spool",
        "matchering-web.lock",
        "my-notes.txt",
        "db.sqlite3",
        "media",
        "media/mix.wav",
        "media/Matchering_16bit_Mix_a1B2.wav",
        "media/notes.txt",
        "media/keep.wav",
    }
    assert names(beside) == before and (volume / "my-notes.txt").read_bytes() == b"mine, not yours"
    assert f"Removed {freed / MIB:.2f} MiB that earlier runs left in {volume}" in caplog.text


def test_leftovers_go_with_the_folder_of_a_job_and_the_parts_of_uploads(volume: Path) -> None:
    (volume / "jobs" / JOB / "01" / "master-24.wav").write_bytes(NOTE)
    (volume / "jobs" / ("d" * 43) / "01").mkdir(parents=True)
    sweep.leftovers(str(volume))
    assert list((volume / "jobs").iterdir()) == [] and list((volume / "files").iterdir()) == []
    assert sweep.leftovers(str(volume)) == 0


def test_leftovers_leave_unrelated_files_inside_the_cache(volume: Path) -> None:
    for name in ("spool", "files", "jobs"):
        (volume / name / "keep").write_bytes(NOTE)
    sweep.leftovers(str(volume))
    for name in ("spool", "files", "jobs"):
        assert (volume / name / "keep").read_bytes() == NOTE


def test_leftovers_never_follow_a_link_out_of_the_data_folder(volume: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / UPLOAD).write_bytes(NOTE)
    link(outside, volume / "jobs" / ("d" * 43), folder=True)
    (volume / "files").rename(volume / "files-moved")
    link(outside, volume / "files", folder=True)
    sweep.leftovers(str(volume))
    assert names(outside) == {UPLOAD} and (outside / UPLOAD).read_bytes() == NOTE
    assert (volume / "files-moved" / UPLOAD).exists()
    assert (volume / "jobs" / ("d" * 43)).is_symlink()


def test_leftovers_that_cannot_be_removed_stay_and_are_reported(
    volume: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = sweep.shutil.rmtree

    def stubborn(path: Any, *args: Any, **kwargs: Any) -> None:
        if path.endswith(JOB):
            raise PermissionError(errno.EACCES, "Permission denied", path)
        real(path, *args, **kwargs)

    monkeypatch.setattr(sweep.shutil, "rmtree", stubborn)
    sweep.leftovers(str(volume))
    assert (volume / "jobs" / JOB / "01" / "master-16.wav").exists()
    assert JOB in caplog.text and "could not be removed" in caplog.text and "Permission denied" in caplog.text
    assert list((volume / "files").iterdir()) == []


# The leftovers of 0.1.x


def test_old_removes_what_its_database_names_and_the_database_and_nothing_else(
    volume: Path, caplog: pytest.LogCaptureFixture
) -> None:
    sweep.old(str(volume))
    assert sorted(entry.name for entry in (volume / "media").iterdir()) == ["keep.wav", "notes.txt"]
    assert not (volume / "db.sqlite3").exists()
    assert "Removed 2 files of Matchering Web 0.1" in caplog.text
    # Nothing of 1.0 was touched
    assert (volume / "files" / UPLOAD).exists() and (volume / "matchering-web.lock").exists()


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_old_leaves_recovery_and_the_files_to_the_legacy_app(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, suffix: str
) -> None:
    old_volume(tmp_path, {"mix.wav": NOTE}, ["mix.wav"], [])
    journal = tmp_path / ("db.sqlite3" + suffix)
    journal.write_bytes(b"left by a crash")
    sweep.old(str(tmp_path))
    assert (tmp_path / "db.sqlite3").is_file() and journal.read_bytes() == b"left by a crash"
    assert (tmp_path / "media" / "mix.wav").read_bytes() == NOTE
    assert "SQLite journal present" in caplog.text


def test_old_keeps_a_database_with_unrelated_tables(tmp_path: Path) -> None:
    old_volume(tmp_path, {"mix.wav": NOTE}, ["mix.wav"], [])
    with closing(sqlite3.connect(tmp_path / "db.sqlite3")) as database:
        database.execute("CREATE TABLE other (id integer primary key)")
    sweep.old(str(tmp_path))
    assert (tmp_path / "db.sqlite3").exists()
    assert (tmp_path / "media" / "mix.wav").read_bytes() == NOTE


def test_old_removes_a_database_whose_files_are_gone_already(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    old_volume(data, {}, ["gone.wav", ""], [])
    sweep.old(str(data))
    assert list(data.iterdir()) == []


@pytest.mark.parametrize(
    "content",
    [
        b"not a database at all",
        b"",
        b"CREATE TABLE other (id integer primary key);",
        b"CREATE TABLE mgw_back_mgfile (id integer primary key);",
        b"CREATE TABLE mgw_back_mgfile (id integer primary key, file varchar(255));",
    ],
    ids=["text", "empty", "other-tables", "old-name-other-columns", "one-of-the-tables"],
)
def test_old_leaves_a_database_that_is_not_the_one_of_0_1_and_every_file_with_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    data = tmp_path / "data"
    (data / "media").mkdir(parents=True)
    (data / "media" / "mix.wav").write_bytes(NOTE)
    if content.startswith(b"CREATE"):
        with closing(sqlite3.connect(data / "db.sqlite3")) as database:
            database.executescript(content.decode())
    else:
        (data / "db.sqlite3").write_bytes(content)
    sweep.old(str(data))
    assert (data / "media" / "mix.wav").read_bytes() == NOTE and (data / "db.sqlite3").exists()
    assert "cannot be read as the database of Matchering Web 0.1" in caplog.text


def test_old_leaves_a_media_folder_that_no_database_vouches_for(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data = tmp_path / "data"
    (data / "media").mkdir(parents=True)
    (data / "media" / "mix.wav").write_bytes(NOTE)
    sweep.old(str(data))
    assert (data / "media" / "mix.wav").read_bytes() == NOTE
    assert "no database of Matchering Web 0.1 identifies its files" in caplog.text


@pytest.mark.parametrize(
    "name", ["../outside.wav", "absolute", "..\\outside.wav", "folder/../../outside.wav", ".", "nul\x00.wav"]
)
def test_old_takes_a_stored_name_only_as_a_plain_path_inside_media(tmp_path: Path, name: str) -> None:
    data = tmp_path / "data"
    (data / "media").mkdir(parents=True)
    outside = data / "outside.wav"
    outside.write_bytes(NOTE)
    if name == "absolute":
        # The full path of a file that exists: the one way out that a root in the name opens
        name = str(outside.resolve())
    with closing(sqlite3.connect(data / "db.sqlite3")) as database:
        database.executescript(OLD_SCHEMA)
        database.execute("INSERT INTO mgw_back_mgfile (file, title) VALUES (?, ?)", (name, "t"))
        database.commit()
    sweep.old(str(data))
    assert outside.read_bytes() == NOTE and (data / "db.sqlite3").exists()


def test_old_follows_no_link_on_the_way_to_a_named_file(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    data = tmp_path / "data"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "mix.wav").write_bytes(NOTE)
    old_volume(data, {}, ["linked.wav"], [])
    link(outside / "mix.wav", data / "media" / "linked.wav")
    sweep.old(str(data))
    assert (outside / "mix.wav").read_bytes() == NOTE
    assert (data / "media" / "linked.wav").is_symlink() and (data / "db.sqlite3").exists()
    assert "not a regular file under media" in caplog.text and "could not be removed" in caplog.text


def test_old_keeps_the_database_while_a_file_it_names_could_not_be_removed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    old_volume(data, {"mix.wav": NOTE, "second.wav": NOTE}, ["mix.wav", "second.wav"], [])
    real = sweep.os.remove

    def stubborn(path: Any, *args: Any, **kwargs: Any) -> None:
        if path.endswith("second.wav"):
            raise PermissionError(errno.EACCES, "Permission denied", path)
        real(path, *args, **kwargs)

    monkeypatch.setattr(sweep.os, "remove", stubborn)
    sweep.old(str(data))
    assert not (data / "media" / "mix.wav").exists()
    assert (data / "media" / "second.wav").exists() and (data / "db.sqlite3").exists()
    assert "1 of the files it names could not be removed" in caplog.text


def test_old_leaves_out_a_stored_name_that_is_no_text(tmp_path: Path) -> None:
    """A blank upload of the old application is stored as no text at all."""
    data = tmp_path / "data"
    (data / "media").mkdir(parents=True)
    with closing(sqlite3.connect(data / "db.sqlite3")) as database:
        database.executescript(OLD_SCHEMA)
        database.execute("INSERT INTO mgw_back_mgfile (file, title) VALUES (?, ?)", (None, "t"))
        database.commit()
    sweep.old(str(data))
    assert list(data.iterdir()) == []


def test_old_reports_a_database_that_cannot_be_removed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_volume(tmp_path, {"mix.wav": NOTE}, ["mix.wav"], [])
    real = os.remove

    def refuse(path: str) -> None:
        if path.endswith("db.sqlite3"):
            raise PermissionError(errno.EACCES, "Permission denied", path)
        real(path)

    monkeypatch.setattr(sweep.os, "remove", refuse)
    sweep.old(str(tmp_path))
    assert (tmp_path / "db.sqlite3").exists()
    assert not (tmp_path / "media" / "mix.wav").exists()
    assert "db.sqlite3" in caplog.text and "could not be removed" in caplog.text
    assert "and its database" not in caplog.text


def test_old_leaves_a_link_in_place_of_the_media_folder(tmp_path: Path) -> None:
    data = tmp_path / "data"
    old_volume(data, {"mix.wav": NOTE}, ["mix.wav"], [])
    (data / "media").rename(tmp_path / "outside")
    link(tmp_path / "outside", data / "media", folder=True)
    sweep.old(str(data))
    assert (tmp_path / "outside" / "mix.wav").read_bytes() == NOTE
    assert (data / "db.sqlite3").exists()


def test_old_leaves_a_database_that_is_a_link_alone_with_what_it_points_to(tmp_path: Path) -> None:
    data = tmp_path / "data"
    old_volume(data, {"mix.wav": NOTE}, ["mix.wav"], [])
    (data / "db.sqlite3").rename(tmp_path / "elsewhere.sqlite3")
    link(tmp_path / "elsewhere.sqlite3", data / "db.sqlite3")
    before = (tmp_path / "elsewhere.sqlite3").read_bytes()
    sweep.old(str(data))
    assert (tmp_path / "elsewhere.sqlite3").read_bytes() == before
    assert (data / "media" / "mix.wav").read_bytes() == NOTE and (data / "db.sqlite3").is_symlink()


# The lock of the data folder


def test_the_folder_is_taken_by_one_server_at_a_time_and_freed_with_its_handle(tmp_path: Path) -> None:
    folder = str(tmp_path / "data")
    handle = sweep.hold(folder)
    assert handle is not None and (tmp_path / "data" / sweep.LOCK).exists()
    with pytest.raises(sweep.Taken):
        sweep.hold(folder)
    assert handle is not None
    os.close(handle)
    again = sweep.hold(folder)
    assert again is not None
    os.close(again)


def test_the_lock_cannot_be_a_link_to_another_file(tmp_path: Path) -> None:
    other = tmp_path / "outside"
    other.touch()
    link(other, tmp_path / sweep.LOCK)
    with pytest.raises(FileExistsError):
        sweep.hold(str(tmp_path))


def test_the_lock_goes_with_the_process_that_held_it(tmp_path: Path) -> None:
    folder = str(tmp_path / "data")
    assert matchering_web.__file__ is not None
    sources = Path(matchering_web.__file__).resolve().parent.parent
    holder = subprocess.Popen(
        [sys.executable, "-B", "-c", HOLDER, folder],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(sources)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        assert holder.stdout is not None and holder.stderr is not None
        assert holder.stdout.readline().strip() == b"held", holder.stderr.read()
        with pytest.raises(sweep.Taken):
            sweep.hold(folder)
    finally:
        holder.kill()
        holder.wait(60)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            handle = sweep.hold(folder)
            break
        except sweep.Taken:
            # Some file systems let go of a lock a moment after the process is gone
            time.sleep(0.05)
    else:
        raise AssertionError("The lock outlived its process")
    assert handle is not None
    os.close(handle)


def test_where_no_lock_can_be_made_the_folder_is_served_and_its_files_are_left(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(handle: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(sweep, "_lock", unsupported)
    assert sweep.hold(str(tmp_path / "data")) is None
    assert (tmp_path / "data" / sweep.LOCK).exists()
    assert "cannot be locked on this file system" in caplog.text
