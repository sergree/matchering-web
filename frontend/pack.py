# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Bundle only the three pure Python distributions installed by uv from the Local lock."""

import base64
import hashlib
import json
from importlib.metadata import distribution, version
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

BUILD = Path(__file__).parent / "build"
PACKAGES = ("matchering", "matchering-lowess", "matchering-resampler")


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    path = BUILD / "core.zip"
    with ZipFile(path, "w") as archive:
        for name in PACKAGES:
            package = distribution(name)
            folder = name.replace("-", "_")
            files = {file.as_posix(): file for file in package.files or []}
            if f"{folder}/__init__.py" not in files:
                raise ValueError(f"Missing package code for {name}")
            for key, file in sorted(files.items()):
                root = key.split("/")[0]
                module = root == folder and key.endswith((".py", ".typed"))
                metadata = root.endswith(".dist-info") and (file.name == "METADATA" or "/licenses/" in key)
                if module or metadata:
                    member = ZipInfo(key)
                    member.create_system = 3
                    archive.writestr(member, file.read_binary(), compress_type=ZIP_DEFLATED)

    digest = base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode("ascii")
    info = {
        "web": version("matchering-web"),
        "core": version("matchering"),
        "size": path.stat().st_size,
        "integrity": "sha256-" + digest,
    }
    (BUILD / "versions.json").write_text(json.dumps(info), encoding="utf-8")


if __name__ == "__main__":
    main()
