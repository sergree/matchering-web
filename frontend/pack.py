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


def _write_member(archive: ZipFile, name: str, data: str | bytes) -> None:
    member = ZipInfo(name)
    member.create_system = 3  # Use Unix metadata on every build host
    archive.writestr(member, data, compress_type=ZIP_DEFLATED)


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    path = BUILD / "core.zip"
    sources = [
        "Matchering Core (GPL-3.0-or-later)",
        "The core ZIP contains the Python sources and each package's license.",
    ]
    with ZipFile(path, "w") as archive:
        # Only the shared header check belongs in the worker
        module = "matchering_web/wav.py"
        source = (BUILD.parents[1] / "src" / module).read_text(encoding="utf-8")
        _write_member(archive, module, source)
        for name in PACKAGES:
            package = distribution(name)
            folder = name.replace("-", "_")
            files = {file.as_posix(): file for file in package.files or []}
            if f"{folder}/__init__.py" not in files:
                raise ValueError(f"Missing package code for {name}")
            license_text = package.read_text("licenses/LICENSE") or ""
            if not license_text.strip() or not any(key.endswith(".dist-info/licenses/LICENSE") for key in files):
                raise ValueError(f"Missing license for {name}")
            origin = json.loads(package.read_text("direct_url.json") or "{}")
            commit = origin.get("vcs_info", {}).get("commit_id")
            source = (
                f"https://github.com/sergree/matchering/tree/{commit}"
                if commit
                else f"https://pypi.org/project/{name}/{package.version}/"
            )
            sources.append(f"{name} {package.version}  {source}")
            for key, file in sorted(files.items()):
                root = key.split("/")[0]
                module = root == folder and key.endswith((".py", ".typed"))
                metadata = root.endswith(".dist-info") and (file.name == "METADATA" or "/licenses/" in key)
                if module or metadata:
                    _write_member(archive, key, file.read_binary())

    digest = base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode("ascii")
    info = {
        "web": version("matchering-web"),
        "core": version("matchering"),
        "size": path.stat().st_size,
        "integrity": "sha256-" + digest,
    }
    (BUILD / "versions.json").write_text(json.dumps(info), encoding="utf-8")
    (BUILD / "core-notices.txt").write_text("\n".join(sources), encoding="utf-8")


if __name__ == "__main__":
    main()
