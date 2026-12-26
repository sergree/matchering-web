# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Run the same Core in the worker's in-memory filesystem. User filenames never become paths."""

import gc
import json
from dataclasses import replace
from pathlib import Path

import matchering as mg
import soundfile as sf
from matchering.checker import check_equality
from matchering.report import measure

from matchering_web.wav import ends_early

CONFIG = mg.Config(temp_folder="/tmp", max_length=600)
LOCAL_MAX_LENGTH = int(mg.Config().max_length)
ROOT = Path("audio")
MIX = ROOT / "mix"
REF = ROOT / "ref"
PROFILE = ROOT / "reference.mgprofile"
MASTER = ROOT / "wav24.wav"
STAGES = {
    mg.Code.INFO_LOADING: "loading",
    mg.Code.INFO_MATCHING_LEVELS: "matching_levels",
    mg.Code.INFO_MATCHING_FREQS: "matching_eq",
    mg.Code.INFO_CORRECTING_LEVELS: "correcting_levels",
    mg.Code.INFO_FINALIZING: "finalizing",
    mg.Code.INFO_EXPORTING: "exporting",
    mg.Code.INFO_MAKING_PREVIEWS: "making_previews",
}


class InvalidFile(Exception):
    pass


class BrowserLimit(InvalidFile):
    pass


def check_audio(path: Path) -> None:
    if ends_early(path):
        raise InvalidFile("This WAV ends early. Export the whole track again.")
    try:
        # SoundFile bounds read() by the frame count of a seekable file. Validate that count
        # on the very same immutable input before Core is allowed to allocate an array.
        with sf.SoundFile(str(path)) as audio:
            if not audio.seekable() or audio.format not in {"WAV", "WAVEX", "FLAC", "MP3"} or audio.frames < 1:
                raise InvalidFile("Choose a WAV, FLAC or MP3 with audio.")
            if audio.channels not in (1, 2):
                raise InvalidFile("Export this track in mono or stereo.")
            if audio.frames > LOCAL_MAX_LENGTH * audio.samplerate:
                raise InvalidFile(f"Choose a track no longer than {LOCAL_MAX_LENGTH // 60} minutes.")
            if audio.frames * CONFIG.internal_sample_rate // audio.samplerate <= CONFIG.fft_size:
                raise InvalidFile("This track is too short. Choose a longer recording.")
            if audio.frames > CONFIG.max_length * audio.samplerate:
                raise BrowserLimit("Browser supports up to 10 minutes per track.")
            if audio.samplerate not in (44100, 48000):
                raise BrowserLimit("For Browser, choose audio at 44.1 or 48 kHz.")
    except (RuntimeError, ValueError, OSError) as exc:
        raise InvalidFile("Could not read the audio. Try a WAV, FLAC or MP3.") from exc


def load_profile(path: Path) -> mg.Profile:
    profile = mg.Profile.load(path)
    profile.validate(CONFIG)
    if len(profile.analyses) > 39:
        raise InvalidFile("Choose a profile with up to 39 references.")
    return profile


def inspect_file(profile: bool) -> dict:
    file = ROOT / "check"
    if profile:
        return {"count": len(load_profile(file).analyses)}
    check_audio(file)
    return {}


def prepare(path: Path, role: str):
    return mg.check(*mg.load(str(path), role, "/tmp"), CONFIG, role)[0]


class Session:
    def __init__(self) -> None:
        ROOT.mkdir(exist_ok=True)
        self.combined: mg.Profile | None = None
        self.imported = False

    def clear(self) -> None:
        self.combined = None
        self.imported = False
        mg.log()
        for path in ROOT.iterdir():
            path.unlink()
        gc.collect()

    def append(self) -> None:
        check_audio(REF)
        # A profile has no samples for the duplicate check. Compare candidates before releasing each file.
        left, right = sf.info(str(MIX)), sf.info(str(REF))
        if abs(left.frames / left.samplerate - right.frames / right.samplerate) <= 2 / CONFIG.internal_sample_rate:
            check_equality(prepare(MIX, "target"), prepare(REF, "reference"))
        part = mg.analyze(str(REF), config=CONFIG)
        if self.combined is None:
            self.combined = part
        else:
            self.combined = replace(self.combined, analyses=self.combined.analyses + part.analyses)
        REF.unlink()

    def master(self, options: str, progress) -> dict:
        settings = json.loads(options)
        dither = settings["dither"]
        if PROFILE.exists():
            source: mg.Profile | str = load_profile(PROFILE)
            self.imported = True
        elif self.combined is not None:
            source = self.combined
        else:
            check_audio(REF)
            source = str(REF)
        outputs = [mg.pcm16(ROOT / "wav16.wav", dither=dither), mg.pcm24(MASTER, dither=dither)]
        if settings["float32"]:
            outputs.append(mg.Result(ROOT / "wav32.wav", "FLOAT", use_limiter=False, normalize=False))
        warnings = set()

        def stage(message: str) -> None:
            if (name := STAGES.get(int(message[:4]))) is not None:
                progress(name)

        mg.log(info_handler=stage, warning_handler=lambda line: warnings.add(int(line[:4])), show_codes=True)
        try:
            report = mg.process(
                MIX,
                source,
                outputs,
                config=mg.Config(temp_folder="/tmp", max_length=CONFIG.max_length, eq_strength=settings["eq_strength"]),
                preview_target=mg.pcm16(ROOT / "preview_target.wav", dither=dither),
                preview_result=mg.pcm16(ROOT / "preview_result.wav", dither=dither),
            ).to_dict()
        finally:
            mg.log()
        return {"warnings": sorted(warnings), "report": {"eq": report["eq"], "limiter": report["limiter"]}}

    def prepare_profile(self) -> dict:
        if self.imported:
            return {"available": False}
        # Only Details needs a file. Reuse the analyses already made for a set of references.
        profile = self.combined if self.combined is not None else mg.analyze(str(REF), config=CONFIG)
        profile.save(PROFILE)
        return {"available": True}

    def details(self) -> dict:
        result = {}
        for key, read in (
            ("before", lambda: (prepare(MIX, "target"), CONFIG.internal_sample_rate)),
            ("after", lambda: sf.read(str(MASTER), always_2d=True)),
        ):
            try:
                result[key] = measure(*read()).to_dict()
            except (mg.ModuleError, OSError, ValueError, RuntimeError):
                result["error"] = "Some measurements are unavailable."
        return {"levels": result}


def call(operation) -> str:
    try:
        return json.dumps(operation() or {}, allow_nan=False)
    except mg.ModuleError as error:
        return json.dumps({"error": error.message, "code": error.code.value})
    except InvalidFile as error:
        return json.dumps({"error": str(error), "local": isinstance(error, BrowserLimit)})
