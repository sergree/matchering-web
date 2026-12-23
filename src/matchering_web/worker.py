# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The work of a temporary process, and the small tasks that the server sends to it.

Nothing heavy is imported at the top, so a worker that only stands in for the real one starts at once.
"""

import os
import traceback
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sys

    if sys.platform == "win32":
        from multiprocessing.connection import PipeConnection as PipeEnd
    else:
        from multiprocessing.connection import Connection as PipeEnd


@dataclass(frozen=True)
class Task:
    """The paths that one mix needs."""

    target: str
    # The reference of a job with one mix and one reference, which needs no profile
    reference: str
    profile: str | None
    # References as long as the mix: a profile keeps no samples, so their files are compared
    candidates: tuple[str, ...]
    wav16: str
    wav24: str
    preview_target: str
    preview_result: str


@dataclass(frozen=True)
class Analysis:
    """The paths that the shared profile of a job needs."""

    references: tuple[str, ...]
    profile: str


def master(task: Task, sender: "PipeEnd") -> None:
    """Master one mix and report back to the server."""
    import matchering as mg

    mg.log(info_handler=lambda message: sender.send(("stage", message)), show_codes=True)
    try:
        profile = task.profile
        if profile is None:
            reference: str | mg.Profile = task.reference
        else:
            if task.candidates:
                # The comparison reads the mix a second time, so only a reference of the same length justifies it
                _refuse_twin(task, os.path.dirname(profile))
            reference = mg.Profile.load(profile)
        mg.process(
            target=task.target,
            reference=reference,
            results=[mg.pcm16(task.wav16), mg.pcm24(task.wav24)],
            preview_target=mg.pcm16(task.preview_target),
            preview_result=mg.pcm16(task.preview_result),
        )
    except mg.ModuleError as error:
        sender.send(("error", str(error)))
    except Exception:
        sender.send(("crash", traceback.format_exc()))
    else:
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
        sender.send(("error", str(error)))
    except Exception:
        sender.send(("crash", traceback.format_exc()))
    else:
        sender.send(("done", None))
    finally:
        sender.close()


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
