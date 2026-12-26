# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Check license discovery without depending on the host's installed packages."""

import re
from importlib.metadata import Distribution
from pathlib import Path

import pytest

from .check_licenses import check_package


@pytest.mark.parametrize(
    ("name", "license_path", "other"),
    [
        ("soundfile", "LICENSE", "_soundfile_data/COPYING"),
        ("numpy", "licenses/LICENSE.txt", "numpy-1.dist-info/licenses/numpy/libdivide/LICENSE.txt"),
        ("scipy", "LICENSE.txt", "scipy/_lib/_uarray/LICENSE"),
    ],
)
def test_dependency_notice_cannot_replace_the_package_license(
    tmp_path: Path, name: str, license_path: str, other: str
) -> None:
    info = tmp_path / f"{name}-1.dist-info"
    info.mkdir()
    declared = "" if name == "scipy" else f"License-File: {Path(license_path).name}\n"
    (info / "METADATA").write_text(f"Name: {name}\nVersion: 1\n{declared}", encoding="utf-8")
    (info / "RECORD").write_text(f"{info.name}/{license_path},,\n{other},,\n", encoding="utf-8")
    extra = tmp_path / other
    extra.parent.mkdir(parents=True)
    extra.write_text("Another library", encoding="utf-8")
    package = Distribution.at(info)
    license_file = info / license_path
    with pytest.raises(SystemExit, match=name):
        check_package(package)
    license_file.write_text("  \n", encoding="utf-8")
    with pytest.raises(SystemExit, match=name):
        check_package(package)
    license_file.write_text("Package license", encoding="utf-8")
    check_package(package)


def test_all_declared_licenses_must_be_present(tmp_path: Path) -> None:
    info = tmp_path / "example-1.dist-info"
    (info / "licenses").mkdir(parents=True)
    (info / "METADATA").write_text(
        "Name: example\nVersion: 1\nLicense-File: LICENSE\nLicense-File: LICENSE.APACHE\n", encoding="utf-8"
    )
    (info / "licenses/LICENSE").write_text("Package license", encoding="utf-8")
    with pytest.raises(SystemExit, match=r"LICENSE\.APACHE"):
        check_package(Distribution.at(info))


def test_readme_license_link_works_outside_github() -> None:
    readme = Path(__file__).resolve().parents[1] / "README.md"
    assert re.search(
        r"\]\(https://github\.com/sergree/matchering-web/blob/[^/]+/LICENSES\.md\)",
        readme.read_text(encoding="utf-8"),
    )
