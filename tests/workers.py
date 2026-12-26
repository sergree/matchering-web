# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Worker sources for the temporary, importable modules in conftest."""

IDLE_WORKER = '''"""A worker that writes stand-in outputs, reports the first stage, and stays until it is stopped."""

import os
import time


def wait(task, sender):
    root = os.path.dirname(os.path.dirname(task.target))
    with open(os.path.join(root, "started.txt"), "a", encoding="utf-8") as log:
        log.write(task.target + "\\n")
    for path in (task.wav16, task.wav24, task.preview_target, task.preview_result):
        with open(path, "wb") as output:
            output.write(b"still being written")
    sender.send(("stage", "2003: Loading and analysis"))
    time.sleep(300)
'''
LIAR_WORKER = '''"""A worker that reports an outcome it did not reach, or dies instead of leaving normally."""

import os


def done_then_die(task, sender):
    for path in (task.wav16, task.wav24, task.preview_target, task.preview_result):
        with open(path, "wb") as output:
            output.write(b"not a real master")
    sender.send(("done", None))
    sender.close()
    os._exit(3)


def done_without_files(task, sender):
    sender.send(("done", None))
    sender.close()


def error_then_die(task, sender):
    sender.send(("error", (4005, "The TARGET and REFERENCE files are the same. They must be different")))
    sender.close()
    os._exit(1)


def error_without_code(task, sender):
    sender.send(("error", (None, "The worker is unhappy, and that is all it says")))
    sender.close()
'''
HANDLER_WORKER = '''"""A worker that says whether its process ignores Ctrl+C, and ends."""

import signal


def seen(task, sender):
    sender.send(("seen", signal.getsignal(signal.SIGINT) is signal.SIG_IGN))
    sender.close()
'''
# Stand-ins for a job with several mixes. A worker for mixes tells them apart by the folder of its outputs,
# and a worker for the analysis copies a profile that the real library wrote.
ALBUM_WORKER = '''"""Stand-ins for the steps of a job with several mixes."""

import os
import shutil
import time
import wave

TEMPLATE = $PROFILE
SAME = $SAME
SILENT = $SILENT
PATHS = ("wav16", "wav24", "preview_target", "preview_result")


def clip(path):
    with wave.open(path, "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(44100)
        output.writeframes((os.path.basename(path).encode() * 20)[:400])


def finish(task, sender):
    for name in PATHS:
        clip(getattr(task, name))
    sender.send(("done", None))
    sender.close()


def begin(task, sender, code):
    for name in PATHS:
        with open(getattr(task, name), "wb") as output:
            output.write(b"still being written")
    sender.send(("stage", code))


def second(task):
    return os.path.basename(os.path.dirname(task.wav16)) == "02"


def hold_second(task, sender):
    if second(task):
        begin(task, sender, "2005: Matching the frequency response")
        time.sleep(300)
    finish(task, sender)


def fail_second(task, sender):
    if second(task):
        sender.send(("error", (4005, SAME)))
        sender.close()
        return
    finish(task, sender)


def die_second(task, sender):
    if second(task):
        begin(task, sender, "2004: Matching the levels")
        os._exit(3)
    finish(task, sender)


def cut_second(task, sender):
    """Leave WAVs that end early, the way a writer on a full disk does, once the test lets it go."""
    if not second(task):
        finish(task, sender)
        return
    begin(task, sender, "2008: Exporting the results")
    root = os.path.dirname(os.path.dirname(task.target))
    while not os.path.exists(os.path.join(root, "release")):
        time.sleep(0.01)
    for name in PATHS:
        clip(getattr(task, name))
        with open(getattr(task, name), "r+b") as output:
            output.truncate(200)
    sender.send(("done", None))
    sender.close()


def wait_at(task, sender, place):
    """Finish every mix, the one in the given folder only once the test lets it go."""
    if os.path.basename(os.path.dirname(task.wav16)) == place:
        begin(task, sender, "2003: Loading and analysis")
        root = os.path.dirname(os.path.dirname(task.target))
        while not os.path.exists(os.path.join(root, "release")):
            time.sleep(0.01)
    finish(task, sender)


def wait_first(task, sender):
    wait_at(task, sender, "01")


def wait_last(task, sender):
    wait_at(task, sender, "03")


def scan(task, sender):
    for path in task.references:
        sender.send(("reference", path))
    shutil.copyfile(TEMPLATE, task.profile)
    sender.send(("done", None))
    sender.close()


def whole_then_die(task, sender):
    """Leave whole files, say done, and die instead of leaving normally."""
    for name in PATHS:
        clip(getattr(task, name))
    sender.send(("done", None))
    sender.close()
    os._exit(3)


def done_and_stay(task, sender):
    """Leave whole files, say done, close the pipe, and not leave at all."""
    for name in PATHS:
        clip(getattr(task, name))
    sender.send(("done", None))
    sender.close()
    time.sleep(300)


def scan_without_profile(task, sender):
    for path in task.references:
        sender.send(("reference", path))
    sender.send(("done", None))
    sender.close()


def scan_and_die(task, sender):
    scan(task, sender)
    os._exit(1)


def hold_reference(task, sender, place):
    for path in task.references[:place]:
        sender.send(("reference", path))
    time.sleep(300)


def hold_first_reference(task, sender):
    hold_reference(task, sender, 1)


def hold_second_reference(task, sender):
    hold_reference(task, sender, 2)


def fail_second_reference(task, sender):
    for path in task.references:
        sender.send(("reference", path))
    sender.send(("error", (4109, SILENT)))
    sender.close()


def die_reference(task, sender):
    sender.send(("reference", task.references[0]))
    os._exit(2)
'''
# Stand-ins for the process that measures one finished mix. They measure nothing: their numbers belong to no track.
DETAILS_WORKER = '''"""Stand-ins for the process that measures one finished mix for its Details."""

import os
import shutil
import time

TEMPLATE = $PROFILE
BEFORE = {"integrated_lufs": -18.4, "true_peak_db": -4.7}
AFTER = {"integrated_lufs": -12.9, "true_peak_db": -0.3}


LOST_MIX = "Traceback (most recent call last): the mix could not be read"
LOST_MASTER = "Traceback (most recent call last): the master could not be read"


def publish_profile(task, sender):
    if task.reference is not None:
        shutil.copyfile(TEMPLATE, task.profile)
        sender.send(("profile", None))


def hold_after_profile(task, sender):
    publish_profile(task, sender)
    time.sleep(300)


def finish(task, sender):
    outcome = {"before": BEFORE, "after": AFTER, "failures": {}}
    publish_profile(task, sender)
    sender.send(("measured", outcome))
    sender.close()


def begin(task):
    root = os.path.dirname(os.path.dirname(task.target))
    with open(os.path.join(root, "measuring.txt"), "a", encoding="utf-8") as log:
        log.write(task.target + "\\n")


def hold(task, sender):
    """Say that it started, and stay until it is stopped."""
    begin(task)
    time.sleep(300)


def die(task, sender):
    begin(task)
    os._exit(3)


def crash(task, sender):
    sender.send(("crash", "Traceback (most recent call last): the stand-in failed on purpose"))
    sender.close()


def no_loudness(task, sender):
    """Measure neither half, make the profile all the same, and say why each half is missing."""
    outcome = {"failures": {"before": LOST_MIX, "after": LOST_MASTER}}
    publish_profile(task, sender)
    sender.send(("measured", outcome))
    sender.close()


def no_before(task, sender):
    """The mix cannot be read again; its master and the profile can."""
    outcome = {"after": AFTER, "failures": {"before": LOST_MIX}}
    publish_profile(task, sender)
    sender.send(("measured", outcome))
    sender.close()


def no_after(task, sender):
    """The master cannot be read; the mix and the profile can."""
    outcome = {"before": BEFORE, "failures": {"after": LOST_MASTER}}
    publish_profile(task, sender)
    sender.send(("measured", outcome))
    sender.close()


def no_profile(task, sender):
    outcome = {"before": BEFORE, "after": AFTER, "failures": {"profile": "Traceback (most recent call last): no profile"}}
    sender.send(("measured", outcome))
    sender.close()


def false_profile(task, sender):
    """Say that the profile was saved, and leave none of it."""
    sender.send(("profile", None))
    outcome = {"before": BEFORE, "after": AFTER}
    sender.send(("measured", outcome))
    sender.close()
'''
