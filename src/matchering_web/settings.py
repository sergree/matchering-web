# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Limits and paths that Matchering Web reads from the environment."""

import os
import tempfile
from dataclasses import dataclass

import matchering as mg

MB = 1024 * 1024
# The server sizes everything by the default settings of the library
LIBRARY = mg.Config()
# The server cannot accept a longer track than the library masters
LONGEST_TRACK_SEC = int(LIBRARY.max_length)
INTERNAL_RATE = LIBRARY.internal_sample_rate
PREVIEW_FRAMES = LIBRARY.preview_size


@dataclass(frozen=True)
class Settings:
    """Limits of one running server."""

    data_dir: str
    max_upload_bytes: int
    max_length_sec: int
    max_decoded_bytes: int
    max_files: int
    max_total_bytes: int
    max_total_decoded_bytes: int
    disk_reserve_bytes: int
    ttl_sec: int

    @classmethod
    def from_env(cls) -> "Settings":
        """Read the MGW_ variables, fall back to their defaults, and refuse what cannot work."""
        return cls(
            data_dir=os.environ.get("MGW_DATA_DIR") or os.path.join(tempfile.gettempdir(), "matchering-web"),
            max_upload_bytes=_positive_int("MGW_MAX_UPLOAD_MB", 256) * MB,
            max_length_sec=_at_most("MGW_MAX_LENGTH_SEC", LONGEST_TRACK_SEC, LONGEST_TRACK_SEC),
            max_decoded_bytes=_positive_int("MGW_MAX_DECODED_MB", 2048) * MB,
            max_files=_positive_int("MGW_MAX_FILES", 40),
            max_total_bytes=_positive_int("MGW_MAX_TOTAL_MB", 8192) * MB,
            max_total_decoded_bytes=_positive_int("MGW_MAX_DECODED_TOTAL_MB", 16384) * MB,
            disk_reserve_bytes=_positive_int("MGW_DISK_RESERVE_MB", 64) * MB,
            ttl_sec=_positive_int("MGW_TTL_MIN", 60) * 60,
        )


def _positive_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number <= 0:
        raise ValueError(f"{name} must be a positive whole number, not {value!r}")
    return number


def _at_most(name: str, default: int, ceiling: int) -> int:
    number = _positive_int(name, default)
    if number > ceiling:
        raise ValueError(f"{name} must be at most {ceiling}, the limit of the library")
    return number
