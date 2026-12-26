# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The process that measures one finished mix: each of its three parts stands on its own."""

import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import matchering as mg
import pytest
import soundfile as sf

from matchering_web.worker import Measurement, measure

from .helpers import RATE, signal_of, wav_bytes

if TYPE_CHECKING:
    import numpy as np

    from matchering_web.worker import PipeEnd


def files_of(folder: Path) -> tuple[Path, Path]:
    """A mix of four seconds and what stands in for its 24-bit master: another mix of another sound."""
    mix, master = folder / "mix.wav", folder / "master-24.wav"
    mix.write_bytes(wav_bytes(4, seed=1, channels=2))
    master.write_bytes(wav_bytes(4, seed=2, channels=2, subtype="PCM_24"))
    return mix, master


def run(task: Measurement) -> dict[str, Any]:
    sent: list[tuple[str, Any]] = []
    measure(task, cast("PipeEnd", SimpleNamespace(send=sent.append, close=lambda: None)))
    assert [kind for kind, _ in sent] == ["measured"]
    return sent[0][1]


def test_a_mix_that_cannot_be_read_again_costs_nothing_but_its_own_half(tmp_path: Path) -> None:
    mix, master = files_of(tmp_path)
    with patch.object(mg, "load", side_effect=OSError("test: the mix is gone")):
        outcome = run(Measurement(str(mix), str(master)))
    # The master is measured all the same, and the lost half is named with its traceback for the log
    assert set(outcome) == {"after", "failures"}
    assert set(outcome["after"]) == {"integrated_lufs", "true_peak_db"}
    assert outcome["after"]["integrated_lufs"] is not None
    assert set(outcome["failures"]) == {"before"} and "OSError" in outcome["failures"]["before"]


def test_a_master_that_cannot_be_read_costs_nothing_but_its_own_half(tmp_path: Path) -> None:
    mix, master = files_of(tmp_path)
    read = sf.read

    def without_master(path: Any, *args: Any, **options: Any) -> Any:
        if str(path) == str(master):
            raise OSError("test: the master is gone")
        return read(path, *args, **options)

    with patch.object(sf, "read", without_master):
        outcome = run(Measurement(str(mix), str(master)))
    assert set(outcome) == {"before", "failures"}
    assert outcome["before"]["integrated_lufs"] is not None
    assert set(outcome["failures"]) == {"after"} and "OSError" in outcome["failures"]["after"]


def test_a_legitimate_null_is_a_measurement_and_not_a_lost_one(tmp_path: Path) -> None:
    mix, master = files_of(tmp_path)
    sf.write(mix, signal_of(0.3, seed=1, channels=2), RATE, format="WAV", subtype="PCM_16")
    outcome = run(Measurement(str(mix), str(master)))
    # Too short to integrate: its loudness is there as a null, the master's is a number, and nothing failed
    assert outcome["before"]["integrated_lufs"] is None and outcome["after"]["integrated_lufs"] is not None
    assert set(outcome["before"]) == {"integrated_lufs", "true_peak_db"} and outcome["failures"] == {}


@pytest.mark.parametrize("measured", [True, False])
def test_the_mix_is_let_go_of_before_the_master_is_read(tmp_path: Path, measured: bool) -> None:
    mix, master = files_of(tmp_path)
    array = signal_of(2, seed=1, channels=2)
    held: list[np.ndarray | None] = [array]
    alive = weakref.ref(array)
    del array

    def load(*args: Any, **options: Any) -> Any:
        # The test hands the array over and keeps nothing of it: only the worker holds it from here
        audio, held[0] = held[0], None
        return audio, RATE

    def refuse(*args: Any, **options: Any) -> Any:
        raise RuntimeError("test: the check of the mix failed")

    read = sf.read
    released: list[bool] = []

    def read_master(*args: Any, **kwargs: Any) -> Any:
        released.append(alive() is None)
        return read(*args, **kwargs)

    with (
        patch.object(mg, "load", load),
        patch.object(mg, "check", mg.check if measured else refuse),
        patch.object(sf, "read", read_master),
    ):
        outcome = run(Measurement(str(mix), str(master)))
    assert released == [True]
    assert "after" in outcome
    assert ("before" in outcome) is measured


def pair_of(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """A mix, what stands in for its master, its reference, and the place of the profile of the pair."""
    mix, master = files_of(tmp_path)
    reference, profile = tmp_path / "reference.wav", tmp_path / "job" / "profile.mgprofile"
    reference.write_bytes(wav_bytes(3, seed=3, channels=2))
    return mix, master, reference, profile


def test_the_profile_of_a_single_pair_is_made_by_the_same_process(tmp_path: Path) -> None:
    mix, master, reference, profile = pair_of(tmp_path)
    task = Measurement(str(mix), str(master), str(reference), str(profile))
    sent: list[tuple[str, Any]] = []
    sender = cast("PipeEnd", SimpleNamespace(send=sent.append, close=lambda: None))

    def before(_: Measurement) -> dict:
        assert sent == [("profile", None)]
        assert len(mg.Profile.load(profile).analyses) == 1
        return {}

    with patch("matchering_web.worker._before", before):
        measure(task, sender)
    assert [kind for kind, _ in sent] == ["profile", "measured"]
    outcome = sent[-1][1]
    assert outcome["failures"] == {}
    assert set(outcome) == {"before", "after", "failures"}


def test_a_profile_that_cannot_be_made_costs_nothing_but_itself(tmp_path: Path) -> None:
    mix, master, reference, profile = pair_of(tmp_path)
    with patch.object(mg, "analyze", side_effect=OSError("test: the reference cannot be read")):
        outcome = run(Measurement(str(mix), str(master), str(reference), str(profile)))
    # Both halves of the loudness are there, and only the profile is named as lost
    assert set(outcome) == {"before", "after", "failures"} and set(outcome["failures"]) == {"profile"}
    assert outcome["before"]["integrated_lufs"] is not None, outcome
    assert outcome["after"]["integrated_lufs"] is not None, outcome
    assert not profile.exists()
