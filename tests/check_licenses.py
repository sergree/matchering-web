# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Run inside the Docker image with only the standard library."""

from importlib.metadata import Distribution, distribution, distributions
from pathlib import Path


def check_package(package: Distribution) -> None:
    # Wheels put their own license in .dist-info/licenses/ or directly in .dist-info/.
    # A vendored library's COPYING file cannot stand in for the package's license.
    def present(name: str) -> bool:
        return bool((package.read_text(f"licenses/{name}") or package.read_text(name) or "").strip())

    label = f"{package.name} {package.version}"
    if not any(present(name) for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING")):
        raise SystemExit(f"Missing package license for {label}")
    for name in package.metadata.get_all("License-File") or ():
        if not present(name):
            raise SystemExit(f"Missing {name} for {label}")


if __name__ == "__main__":
    for package in distributions():
        check_package(package)
    for name in ("_soundfile_data/COPYING", "licensing/license_notes.md"):
        path = distribution("soundfile").locate_file(name)
        if not isinstance(path, Path) or not path.is_file() or not path.read_bytes().strip():
            raise SystemExit(f"Missing SoundFile notice: {name}")
