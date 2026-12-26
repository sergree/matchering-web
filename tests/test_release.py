# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Exercise the tag check as GitHub Actions runs it, without a Git tag or an upload."""

import subprocess
import sys
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "tools" / "ci" / "check_tag.py"
LOCK = "".join(
    f"""
[[package]]
name = "{name}"
version = "{version}"
source = {{ registry = "https://pypi.org/simple" }}
"""
    for name, version in (("matchering", "2.1.0"), ("matchering-lowess", "0.1.0"), ("matchering-resampler", "0.1.0"))
)


def check(tmp_path: Path, tag: str, version: str = "1.0.0", lock: str = LOCK) -> subprocess.CompletedProcess[str]:
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "matchering-web"\nversion = "{version}"\ndependencies = ["matchering==2.1.0"]\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(lock, encoding="utf-8")
    return subprocess.run([sys.executable, CHECK, tag], cwd=tmp_path, text=True, capture_output=True)


@pytest.mark.parametrize(
    ("tag", "version", "stable"),
    [("1.0.0-rc1", "1.0.0rc1", "false"), ("1.0.0", "1.0.0", "true"), ("10.20.30", "10.20.30", "true")],
)
def test_one_tag_for_all_editions(tmp_path: Path, tag: str, version: str, stable: str) -> None:
    result = check(tmp_path, tag, version)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"version={version}\nstable={stable}\n"


@pytest.mark.parametrize(
    "tag", ["v1.0.0", "01.0.0", "1.\uff10.0", "1.0", "1.0.0rc1", "1.0.0-rc0", "1.0.0.dev1", "1.0.0\n"]
)
def test_invalid_tag_cannot_choose_a_release(tmp_path: Path, tag: str) -> None:
    result = check(tmp_path, tag, tag)
    assert result.returncode and not result.stdout
    assert "Expected X.Y.Z" in result.stderr


@pytest.mark.parametrize("tag", ["1.0.0-rc1", "1.0.1"])
def test_wrong_web_version(tmp_path: Path, tag: str) -> None:
    result = check(tmp_path, tag)
    assert result.returncode and not result.stdout
    assert "pyproject.toml" in result.stderr


@pytest.mark.parametrize(
    "lock",
    [
        LOCK.replace("registry =", "git =", 1),
        LOCK.replace("matchering-resampler", "missing"),
        LOCK.replace("matchering-lowess", "matchering"),
        LOCK.replace("2.1.0", "2.1.0.dev0"),
        LOCK.replace("2.1.0", "2.1.1"),
    ],
)
def test_unpublished_or_mismatched_core(tmp_path: Path, lock: str) -> None:
    result = check(tmp_path, "1.0.0", lock=lock)
    assert result.returncode and not result.stdout
    assert "matchering" in result.stderr
