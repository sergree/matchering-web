# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Check WAV chunk sizes before either edition decodes a track."""

import os

OPEN_SIZES = frozenset({0, 0xFFFFFFFF})
MAX_CHUNKS = 4096


def ends_early(path: str | os.PathLike[str]) -> bool:
    """Tell whether a RIFF/WAVE file holds fewer bytes than its own chunks promise.

    Walk chunk headers without reading the audio. Bound the work on a malformed file.
    Other containers are left to the library.
    """
    with open(path, "rb") as handle:
        head = handle.read(12)
        if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
            return False
        size = os.fstat(handle.fileno()).st_size
        riff = int.from_bytes(head[4:8], "little")
        if head[:4] == b"RIFF" and riff not in OPEN_SIZES and size < riff + 8:
            return True
        data_size = None
        for _ in range(MAX_CHUNKS):
            header = handle.read(8)
            if len(header) < 8:
                return False
            name, length = header[:4], int.from_bytes(header[4:8], "little")
            start = handle.tell()
            if name == b"ds64" and length >= 16:
                # RF64 keeps the real sizes of the whole file and of its data in this chunk
                body = handle.read(16)
                if len(body) == 16:
                    data_size = int.from_bytes(body[8:16], "little")
            elif name == b"data":
                length = data_size if data_size is not None else length
                if length in OPEN_SIZES:
                    return False
                if size - start < length:
                    return True
            handle.seek(start + length + (length & 1))
    return False
