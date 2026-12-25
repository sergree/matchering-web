# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Albums with the real library: every file against a direct call, and the errors the library reports."""

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import matchering as mg
import matchering.checker as checker
import pytest
import soundfile as sf

from matchering_web.app import API
from matchering_web.storage import OUTPUT_FILES
from matchering_web.worker import Analysis, Task, analyze, master

from .helpers import (
    MARKER,
    MASTERS,
    OUTPUTS,
    PLENTY,
    RATE,
    SONG,
    Server,
    gone,
    library_message,
    near_twins,
    processes_of,
    signal_of,
    silent_bytes,
    twins,
    wav_bytes,
)

if TYPE_CHECKING:
    from matchering_web.worker import PipeEnd


def stereo(seed: int, seconds: float, rate: int = RATE) -> bytes:
    return wav_bytes(seconds, seed=seed, channels=2, rate=rate)


def master_directly(folder: Path, mix: bytes, references: list[bytes]) -> dict[str, bytes]:
    """Master the same mix with the same references by one plain call, from the audio files."""
    folder.mkdir()
    for number, data in enumerate(references):
        (folder / f"reference-{number}.wav").write_bytes(data)
    (folder / "mix.wav").write_bytes(mix)
    mg.process(
        target=folder / "mix.wav",
        reference=[folder / f"reference-{number}.wav" for number in range(len(references))],
        results=[mg.pcm16(folder / OUTPUT_FILES["wav16"]), mg.pcm24(folder / OUTPUT_FILES["wav24"])],
        preview_target=mg.pcm16(folder / OUTPUT_FILES["preview_target"]),
        preview_result=mg.pcm16(folder / OUTPUT_FILES["preview_result"]),
    )
    return {kind: (folder / OUTPUT_FILES[kind]).read_bytes() for kind in OUTPUTS}


def ids(files: list[dict]) -> list[str]:
    return [file["file_id"] for file in files]


def assert_download(response, expected: bytes, kind: str) -> None:
    """One file came whole and is the very file that the direct call wrote."""
    assert response.status_code == 200
    assert response.headers["content-type"] == ("application/zip" if kind == "zip" else "audio/wav")
    assert len(response.content) == int(response.headers["content-length"]) == len(expected)
    assert response.headers["content-disposition"].startswith("attachment; filename=")
    if kind != "zip":
        sent, plain = sf.info(io.BytesIO(response.content)), sf.info(io.BytesIO(expected))
        assert (sent.samplerate, sent.channels, sent.frames, sent.subtype) == (
            plain.samplerate,
            plain.channels,
            plain.frames,
            plain.subtype,
        )
    # The dither of the library is seeded, so a master with the same samples is also the same file
    assert response.content == expected


def assert_archive(response, expected: list[dict[str, bytes]], placed: list[tuple[int, str]]) -> list[zipfile.ZipInfo]:
    """The ZIP holds both masters of every mix, under numbered names, and nothing else.

    A name keeps the place of its mix in the request, also when a mix before it failed.
    """
    assert_download(response, response.content, "zip")
    assert response.headers["content-disposition"] == (
        "attachment; filename=\"Matchering masters.zip\"; filename*=utf-8''Matchering%20masters.zip"
    )
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        entries = archive.infolist()
        assert [entry.filename for entry in entries] == [
            f"{place:02d} - {stem} (Matchering {bits}-bit).wav" for place, stem in placed for bits in (16, 24)
        ]
        assert len({entry.filename for entry in entries}) == len(entries)
        for position, entry in enumerate(entries):
            assert archive.read(entry) == expected[position // 2][MASTERS[position % 2]]
            assert entry.compress_type == zipfile.ZIP_STORED
        return entries


def test_the_analysis_names_every_reference_once_and_saves_one_profile(tmp_path: Path) -> None:
    first, second = tmp_path / "a.wav", tmp_path / "b.wav"
    first.write_bytes(stereo(1, 1))
    second.write_bytes(stereo(2, 1.5))
    profile = tmp_path / "job" / "profile.mgprofile"
    profile.parent.mkdir()
    sent: list[tuple[str, Any]] = []
    sender = cast("PipeEnd", SimpleNamespace(send=sent.append, close=lambda: None))
    analyze(Analysis((str(first), str(second)), str(profile)), sender)
    # Every reference is named right before its own turn, so that the server knows which one failed
    assert [(kind, value) for kind, value in sent] == [
        ("reference", str(first)),
        ("reference", str(second)),
        ("done", None),
    ]
    saved = mg.Profile.load(profile)
    assert (
        len(saved.analyses) == 2 and saved.internal_sample_rate == 44100 and saved.matchering_version == mg.__version__
    )


def test_three_mixes_and_two_references_give_twelve_wavs_equal_to_direct_calls(server: Server, tmp_path: Path) -> None:
    api, client, clock = server.api, server.client, server.clock
    # Equal names must not mix the files up, a name may be Cyrillic, and the sample rates may differ.
    # The second mix is as long as the second reference once both are resampled, with other sound.
    mixes = [("track.wav", stereo(1, 4)), (f"{SONG}.wav", stereo(2, 2.5, rate=48000)), ("track.wav", stereo(3, 3.5))]
    references = [stereo(4, 3.5), stereo(5, 2.5, rate=48000)]
    targets = [api.upload(name, data) for name, data in mixes]
    refs = [api.upload(f"reference-{number}.wav", data) for number, data in enumerate(references)]
    with processes_of(server) as started:
        status = api.settled(api.start(targets, refs)["job_id"])
    assert status["state"] == "done"
    assert [item["target_id"] for item in status["items"]] == ids(targets)
    assert datetime.fromisoformat(status["expires_at"]) == datetime.fromtimestamp(clock.now + 600, UTC)
    # One process for the profile and one for every mix, each leaving on its own with the code 0
    assert [process.exitcode for process in started] == [0, 0, 0, 0]
    assert not {"stage", "error"} & status.keys()
    expected = [
        master_directly(tmp_path / f"direct-{number}", data, references) for number, (_, data) in enumerate(mixes)
    ]
    # Only the second mix was resampled. Its two reads must yield a single warning.
    assert [item.get("warnings") for item in status["items"]] == [None, [3003], None]
    for item, files in zip(status["items"], expected, strict=True):
        assert item["state"] == "done" and set(item) - {"warnings"} == {"target_id", "state", "report", *OUTPUTS}
        for kind in OUTPUTS:
            assert item[kind].startswith(f"{API}/jobs/{status['job_id']}/files/")
            assert_download(client.get(item[kind]), files[kind], kind)
    # Six masters are in the archive: the previews, the uploads, and the profile stay out
    entries = assert_archive(client.get(status["zip"]), expected, [(1, "track"), (2, SONG), (3, "track")])
    # The Cyrillic name travels as UTF-8, and every desktop can write these names
    assert entries[2].flag_bits & 0x800
    for entry in entries:
        assert not set(entry.filename) & set('\\/:*?"<>|') and ".." not in entry.filename
    # The room that the server asks for before such a job covers what the library really wrote, the profile included:
    # with one byte less than that free above the reserve of the disk, the same job is refused
    folder = server.data / "jobs" / status["job_id"]
    written = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    server.space.free = written - 1 + server.reserve
    body = {"target_ids": ids(targets), "reference_ids": ids(refs)}
    refused = server.client.post(f"{API}/jobs", headers={**MARKER, "Idempotency-Key": "room"}, json=body)
    server.space.free = PLENTY
    assert refused.status_code == 507 and refused.json()["code"] == "not_enough_space", refused.text


@pytest.mark.parametrize(("mix_count", "reference_count", "archive"), [(1, 2, False), (2, 1, True)])
def test_one_side_may_stay_at_one_file(
    server: Server, tmp_path: Path, mix_count: int, reference_count: int, archive: bool
) -> None:
    mixes = [stereo(seed + 1, 4 - seed) for seed in range(mix_count)]
    references = [stereo(seed + 11, 3 + seed) for seed in range(reference_count)]
    targets = [server.api.upload(f"mix-{number}.wav", data) for number, data in enumerate(mixes)]
    refs = [server.api.upload(f"reference-{number}.wav", data) for number, data in enumerate(references)]
    status = server.api.settled(server.api.start(targets, refs)["job_id"])
    assert status["state"] == "done"
    assert ("zip" in status) is archive
    expected = [master_directly(tmp_path / f"direct-{number}", data, references) for number, data in enumerate(mixes)]
    for item, files in zip(status["items"], expected, strict=True):
        for kind in OUTPUTS:
            assert_download(server.client.get(item[kind]), files[kind], kind)
    if archive:
        assert_archive(server.client.get(status["zip"]), expected, [(1, "mix-0"), (2, "mix-1")])


def test_a_mix_that_is_a_reference_in_another_encoding_fails_alone(server: Server, tmp_path: Path) -> None:
    api = server.api
    # A copy of the last reference under another name and in another bit depth: other bytes, the same audio.
    # The noisy reference is as long as the copy, so the copy is also the last one to be compared with.
    reference, copy = twins(seed=5, seconds=2)
    noisy, near = near_twins(seed=8, seconds=2)
    audio = [stereo(1, 4), noisy, reference]
    mixes = [
        api.upload(name, data)
        for name, data in (
            # As long as the copy, but other sound
            ("first.wav", stereo(6, 2)),
            ("copy.wav", copy),
            # The library does not count these as the same: other sound in the noise, another encoding
            ("near.wav", near),
            ("short.wav", stereo(3, 3)),
        )
    ]
    refs = [api.upload(name, data) for name, data in zip(("a.wav", "c.wav", "b.wav"), audio, strict=True)]
    status = api.settled(api.start(mixes, refs)["job_id"])
    assert status["state"] == "partial"
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("failed", {"code": 4005, "message": library_message(4005)}),
        ("done", None),
        ("done", None),
    ]
    assert "error" not in status
    kept = [("first", stereo(6, 2)), ("near", near), ("short", stereo(3, 3))]
    expected = [master_directly(tmp_path / name, data, audio) for name, data in kept]
    assert_archive(server.client.get(status["zip"]), expected, [(1, "first"), (3, "near"), (4, "short")])
    # It is the rule of the library itself: by audio it refuses the copy and masters the near one
    for name, data in zip(("a.wav", "c.wav", "b.wav", "copy.wav", "near.wav"), (*audio, copy, near), strict=True):
        (tmp_path / name).write_bytes(data)
    files = [tmp_path / "a.wav", tmp_path / "c.wav", tmp_path / "b.wav"]
    with pytest.raises(mg.ModuleError, match="4005"):
        mg.process(target=tmp_path / "copy.wav", reference=files, results=[mg.pcm16(tmp_path / "out.wav")])
    mg.process(target=tmp_path / "near.wav", reference=files, results=[mg.pcm16(tmp_path / "out.wav")])


def test_only_the_lossy_mix_gets_a_warning_even_with_an_mp3_reference(server: Server) -> None:
    if not sf.check_format("MP3", "MPEG_LAYER_III"):
        pytest.skip("This libsndfile cannot write MP3 test inputs")

    def mp3(seed: int) -> bytes:
        stream = io.BytesIO()
        sf.write(stream, signal_of(2, seed, channels=2), RATE, format="MP3")
        return stream.getvalue()

    api = server.api
    # Equal lengths make the worker read the MP3 mix twice, once to check for a copy and once to master it.
    mixes = [api.upload("one.mp3", mp3(1)), api.upload("two.wav", stereo(2, 2))]
    reference = api.upload("reference.mp3", mp3(3))
    status = api.settled(api.start(mixes, reference)["job_id"])
    assert status["state"] == "done"
    assert [item.get("warnings") for item in status["items"]] == [[3004], None]


def test_a_silent_mix_fails_with_its_own_code_and_the_others_go_on(server: Server, tmp_path: Path) -> None:
    api = server.api
    # A correct WAV with silence passes the upload: only mastering shows that it has no signal
    mixes = [
        api.upload(name, data)
        for name, data in (("one.wav", stereo(1, 4)), ("two.wav", silent_bytes(4)), ("three.wav", stereo(3, 3)))
    ]
    refs = [api.upload("reference.wav", stereo(9, 4))]
    status = api.settled(api.start(mixes, refs)["job_id"])
    assert status["state"] == "partial"
    assert [(item["state"], item.get("error")) for item in status["items"]] == [
        ("done", None),
        ("failed", {"code": 4006, "message": library_message(4006)}),
        ("done", None),
    ]
    assert "error" not in status
    expected = [
        master_directly(tmp_path / "one", stereo(1, 4), [stereo(9, 4)]),
        master_directly(tmp_path / "three", stereo(3, 3), [stereo(9, 4)]),
    ]
    assert_archive(server.client.get(status["zip"]), expected, [(1, "one"), (3, "three")])


@pytest.mark.parametrize(("bad", "code"), [(silent_bytes(4), 4109), (stereo(8, 0.05), 4103)])
def test_a_reference_the_library_rejects_fails_the_whole_job_and_is_named(
    server: Server, bad: bytes, code: int
) -> None:
    api = server.api
    mixes = [api.upload("one.wav", stereo(1, 4)), api.upload("two.wav", stereo(2, 3))]
    refs = [api.upload("good.wav", stereo(9, 4)), api.upload("bad.wav", bad)]
    with processes_of(server) as started:
        status = api.settled(api.start(mixes, refs)["job_id"])
    assert status["state"] == "failed"
    assert status["error"] == {
        "code": code,
        "message": library_message(code),
        "reference_id": refs[1]["file_id"],
    }
    assert status["items"] == [{"target_id": file, "state": "cancelled"} for file in ids(mixes)]
    assert "zip" not in status and status["expires_at"] is not None
    # No mix was mastered with less than every reference: the analysis is the only process that ran
    assert [process.exitcode for process in started] == [0]
    # The status is final before the folder is gone from the disk
    assert gone(server, f"jobs/{status['job_id']}")
    assert not list(server.data.joinpath("jobs").iterdir())


@pytest.mark.parametrize(
    ("reference_seconds", "reference_rate", "reads", "resamples"), [(1, RATE, 1, 1), (2, RATE, 3, 2)]
)
def test_the_mix_is_read_again_only_for_a_reference_that_may_be_the_same(
    tmp_path: Path, reference_seconds: float, reference_rate: int, reads: int, resamples: int
) -> None:
    mix, reference, profile = (tmp_path / name for name in ("mix.wav", "reference.wav", "shared.mgprofile"))
    mix.write_bytes(stereo(5, 2, rate=48000))
    reference.write_bytes(stereo(3, reference_seconds, rate=reference_rate))
    mg.analyze(reference).save(profile)
    task = Task(
        str(mix),
        str(reference),
        str(profile),
        # A reference of another length cannot be the same audio; one of the same length may be
        (str(reference),) if reference_seconds == 2 else (),
        wav16=str(tmp_path / "0.wav"),
        wav24=str(tmp_path / "1.wav"),
        preview_target=str(tmp_path / "2.wav"),
        preview_result=str(tmp_path / "3.wav"),
    )
    sent: list[tuple[str, Any]] = []
    try:
        with (
            patch.object(sf.SoundFile, "read", autospec=True, side_effect=sf.SoundFile.read) as real_reads,
            patch.object(checker, "resample", wraps=checker.resample) as real_resamples,
        ):
            master(task, cast("PipeEnd", SimpleNamespace(send=sent.append, close=lambda: None)))
    finally:
        mg.log()
    assert sent[-1] == ("done", None), sent
    # The mix is at another rate, so every read of it is resampled; the reference at the rate of the server is not
    assert (real_reads.call_count, real_resamples.call_count) == (reads, resamples)
