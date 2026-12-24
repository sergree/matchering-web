# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The work of a temporary process, and the small tasks that the server sends to it.

Nothing heavy is imported at the top, so a worker that only stands in for the real one starts at once.
"""

import os
import signal
import traceback
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sys

    import matchering as mg

    if sys.platform == "win32":
        from multiprocessing.connection import PipeConnection as PipeEnd
    else:
        from multiprocessing.connection import Connection as PipeEnd

GRAPH_FIELDS = ("eq", "limiter")


@dataclass(frozen=True)
class Task:
    """The paths and the settings that one mix needs."""

    target: str
    # The reference of a job with one mix and one reference, which needs no profile
    reference: str | None
    # The profile that every mix of a job shares, or the one that the client uploaded
    profile: str | None
    # References as long as the mix: a profile keeps no samples, so their files are compared
    candidates: tuple[str, ...]
    wav16: str
    wav24: str
    preview_target: str
    preview_result: str
    # Only a job that asked for a float master has a fifth WAV, and a stand-in for the real worker writes no graph
    wav32: str | None = None
    report: str | None = None
    eq_strength: float = 1.0
    dither: bool = True


@dataclass(frozen=True)
class Analysis:
    """The paths that the shared profile of a job needs."""

    references: tuple[str, ...]
    profile: str


@dataclass(frozen=True)
class Measurement:
    """What the Details of one finished mix need."""

    target: str
    wav24: str
    # Only a single pair from audio has no profile yet: it is made now, from this reference
    reference: str | None = None
    profile: str | None = None


def serve(run: Callable[..., None], task: Task | Analysis | Measurement, sender: "PipeEnd") -> None:
    """Run one step of a job in the process that the server started for it, with Ctrl+C left to the server.

    Windows gives the key to every process of the terminal, and a worker that answered it would end with
    a traceback in the middle of its work. The handler comes before anything that the step loads.
    """
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    run(task, sender)


def master(task: Task, sender: "PipeEnd") -> None:
    """Master one mix, save its EQ graph, and report back to the server."""
    import matchering as mg

    mg.log(
        info_handler=lambda message: sender.send(("stage", message)),
        warning_handler=lambda message: sender.send(("warning", message)),
        show_codes=True,
    )
    try:
        if task.profile is not None:
            if task.candidates:
                # The comparison reads the mix a second time, so only a reference of the same length justifies it
                _refuse_twin(task, os.path.dirname(task.profile))
            reference: str | mg.Profile = mg.Profile.load(task.profile)
        else:
            # One mix with one reference goes straight to the library, like a single pair
            assert task.reference is not None
            reference = task.reference
        results: list[mg.Result] = [mg.pcm16(task.wav16, dither=task.dither), mg.pcm24(task.wav24, dither=task.dither)]
        if task.wav32 is not None:
            # Without the limiter and the normalization the float master keeps its peaks, even above full scale
            results.append(mg.Result(task.wav32, "FLOAT", use_limiter=False, normalize=False))
        report = mg.process(
            target=task.target,
            reference=reference,
            results=results,
            config=mg.Config(temp_folder=os.path.dirname(task.wav16), eq_strength=task.eq_strength),
            preview_target=mg.pcm16(task.preview_target, dither=task.dither),
            preview_result=mg.pcm16(task.preview_result, dither=task.dither),
        )
    except mg.ModuleError as error:
        sender.send(("error", (error.code.value, error.message)))
    except Exception:
        sender.send(("crash", traceback.format_exc()))
    else:
        if task.report is not None:
            try:
                _save_graph(task.report, report)
            except Exception:
                # The masters are written and whole: a graph that could not be saved costs its link and nothing else
                _remove(task.report)
                sender.send(("nograph", traceback.format_exc()))
        sender.send(("done", None))
    finally:
        sender.close()


def analyze(task: Analysis, sender: "PipeEnd") -> None:
    """Analyze every reference once and save what they have in common."""
    import matchering as mg

    folder = os.path.dirname(task.profile)
    try:
        config = mg.Config(temp_folder=folder)
        profiles = []
        for path in task.references:
            # The server names this file when the analysis fails
            sender.send(("reference", path))
            profiles.append(mg.analyze(path, config=config))
        # One profile with every analysis weighs all references equally, however long they are
        shared = replace(profiles[0], analyses=tuple(analysis for profile in profiles for analysis in profile.analyses))
        shared.save(task.profile)
    except mg.ModuleError as error:
        sender.send(("error", (error.code.value, error.message)))
    except Exception:
        sender.send(("crash", traceback.format_exc()))
    else:
        sender.send(("done", None))
    finally:
        sender.close()


def measure(task: Measurement, sender: "PipeEnd") -> None:
    """Measure one finished mix for its Details, and make the profile of a single pair. Nothing is mastered again.

    The profile, the mix, and the master do not depend on each other: what fails costs itself and nothing
    else. The outcome names only what was delivered; `failures` holds the traceback of each part that was not.
    """
    import matchering as mg
    import soundfile as sf
    from matchering.report import measure as loudness

    failures: dict[str, str] = {}
    outcome: dict[str, object] = {"failures": failures}
    if task.reference is not None:
        assert task.profile is not None
        try:
            config = mg.Config(temp_folder=os.path.dirname(task.profile))
            mg.analyze(task.reference, config=config).save(task.profile)
            outcome["profile"] = True
        except Exception:
            _remove(task.profile)
            failures["profile"] = traceback.format_exc()
    try:
        outcome["before"] = _before(task)
    except Exception:
        failures["before"] = traceback.format_exc()
    try:
        master, rate = sf.read(task.wav24, always_2d=True)
        outcome["after"] = loudness(master, rate).to_dict()
    except Exception:
        failures["after"] = traceback.format_exc()
    sender.send(("measured", outcome))
    sender.close()


def _before(task: Measurement) -> dict[str, float | None]:
    """Measure the whole mix the way the library prepares it, and keep nothing of the audio but its numbers.

    The audio lives in this function alone, so it is gone before the master is read, also when measuring failed.
    """
    import matchering as mg
    from matchering.report import measure

    folder = os.path.dirname(task.wav24)
    audio, rate = mg.load(task.target, "target", folder)
    audio, rate = mg.check(audio, rate, mg.Config(temp_folder=folder), "target")
    return measure(audio, rate).to_dict()


def _save_graph(path: str, report: "mg.Report") -> None:
    """Keep the EQ and the limiter of a report, and nothing that names a path of the server."""
    import json

    full = report.to_dict()
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump({name: full[name] for name in GRAPH_FIELDS}, handle, allow_nan=False, separators=(",", ":"))


def _remove(path: str) -> None:
    with suppress(OSError):
        os.remove(path)


def _refuse_twin(task: Task, folder: str) -> None:
    """Fail the mix the way the library does when it is the same audio as one of the references.

    Only the two files themselves can be compared, each prepared the way the library prepares it.
    """
    import matchering as mg
    from matchering.checker import check_equality

    config = mg.Config(temp_folder=folder)
    target, _ = mg.check(*mg.load(task.target, "target", folder), config, "target")
    for path in task.candidates:
        reference, _ = mg.check(*mg.load(path, "reference", folder), config, "reference")
        check_equality(target, reference)
        del reference
