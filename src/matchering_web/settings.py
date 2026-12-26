# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Limits and paths that Matchering Web reads from the environment."""

import os
import tempfile
from dataclasses import dataclass
from urllib.parse import urlsplit

import matchering as mg

MB = 1024 * 1024
# The server sizes everything by the default settings of the library
LIBRARY = mg.Config()
# The server cannot accept a longer track than the library masters
LONGEST_TRACK_SEC = int(LIBRARY.max_length)
INTERNAL_RATE = LIBRARY.internal_sample_rate
PREVIEW_FRAMES = LIBRARY.preview_size
# What one analyzed reference takes in a profile at the very most: two spectra of fft_size / 2 + 1 numbers,
# each written with at most 24 characters, and a separator
PROFILE_REFERENCE_BYTES = 128 * 1024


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
    # Where a Matchering Box is reached on its trusted network, as host and optional port. None keeps loopback alone
    allowed_host: str | None = None

    @property
    def max_profile_bytes(self) -> int:
        """What one uploaded profile may take: the largest profile this server builds itself, with room to spare.

        The limit of a whole upload counts as well: a server that takes little of anything takes little of a profile.
        """
        return min(self.max_upload_bytes, self.max_files * PROFILE_REFERENCE_BYTES)

    @property
    def max_profile_references(self) -> int:
        """How many references an uploaded profile may hold: as many as one job may have beside a mix."""
        return self.max_files - 1

    @classmethod
    def from_env(cls, *, local_only: bool = False) -> "Settings":
        """Read the MGW_ variables, fall back to their defaults, and refuse what cannot work."""
        max_files = _positive_int("MGW_MAX_FILES", 40)
        if max_files < 2:
            raise ValueError("MGW_MAX_FILES must be at least 2 for a mix and a reference")
        return cls(
            data_dir=os.environ.get("MGW_DATA_DIR") or os.path.join(tempfile.gettempdir(), "matchering-web"),
            max_upload_bytes=_positive_int("MGW_MAX_UPLOAD_MB", 256) * MB,
            max_length_sec=_at_most("MGW_MAX_LENGTH_SEC", LONGEST_TRACK_SEC, LONGEST_TRACK_SEC),
            max_decoded_bytes=_positive_int("MGW_MAX_DECODED_MB", 2048) * MB,
            max_files=max_files,
            max_total_bytes=_positive_int("MGW_MAX_TOTAL_MB", 8192) * MB,
            max_total_decoded_bytes=_positive_int("MGW_MAX_DECODED_TOTAL_MB", 16384) * MB,
            disk_reserve_bytes=_positive_int("MGW_DISK_RESERVE_MB", 64) * MB,
            ttl_sec=_positive_int("MGW_TTL_MIN", 60) * 60,
            allowed_host=None if local_only else _address("MGW_ALLOWED_HOST"),
        )


def _address(name: str) -> str | None:
    """The one host, with its optional port, that devices of a trusted network may type in."""
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    try:
        parts = urlsplit("//" + value)
        # Only what a browser sends as the Host header goes: a name, or a number in brackets, with an optional
        # port, and nothing else around it. A number without its brackets fails here on its colons
        plain = (
            not any(char in value for char in "/\\?#@") and not any(map(str.isspace, value)) and not value.endswith(":")
        )
        named = any(char.isalnum() for char in parts.hostname or "")
        fits = named and (parts.port is None or parts.port > 0)
    except ValueError:
        # A port that is no number
        fits = False
    if not (plain and fits):
        raise ValueError(f"{name} must be a host name with an optional port, such as 192.168.1.10:8360, not {value!r}")
    if parts.port is not None:
        # Browsers serialize the port as a decimal number without leading zeros
        value = f"{value.rpartition(':')[0]}:{parts.port}"
    return value.lower()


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
