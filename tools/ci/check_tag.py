# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Check the release before any job gets permission to publish."""

import re
import sys
import tomllib
from pathlib import Path

NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION = rf"{NUMBER}\.{NUMBER}\.{NUMBER}"
CORE = ("matchering", "matchering-lowess", "matchering-resampler")


def main(tag: str) -> None:
    if not re.fullmatch(rf"{VERSION}(-rc[1-9][0-9]*)?", tag):
        sys.exit("Expected X.Y.Z or X.Y.Z-rcN")

    version = tag.replace("-rc", "rc")
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    if project["name"] != "matchering-web" or project["version"] != version:
        sys.exit(f"Expected matchering-web {version} in pyproject.toml")

    # Local and Browser must both use the published Core, even for the first Web RC
    locked = tomllib.loads(Path("uv.lock").read_text(encoding="utf-8"))["package"]
    for name in CORE:
        packages = [package for package in locked if package["name"] == name]
        if len(packages) != 1 or packages[0]["source"] != {"registry": "https://pypi.org/simple"}:
            sys.exit(f"Lock one version of {name} from PyPI")
        if not re.fullmatch(VERSION, packages[0]["version"]):
            sys.exit(f"Expected a stable version of {name}")
        if name == "matchering" and f"matchering=={packages[0]['version']}" not in project["dependencies"]:
            sys.exit("Pin the same version of matchering in pyproject.toml and uv.lock")

    print(f"version={version}")
    print("stable=false" if "-rc" in tag else "stable=true")


if __name__ == "__main__":
    main(sys.argv[1])
