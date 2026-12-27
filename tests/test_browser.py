# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Run the worker's Python entry points with the locked native Core, without downloading Pyodide."""

import json
import runpy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import matchering as mg
import numpy as np
import pytest
import soundfile as sf

import matchering_web

from .helpers import chunk, parts_of, profile_bytes, wav_bytes, wave

BRIDGE = Path(__file__).resolve().parents[1] / "frontend" / "src" / "browser" / "mastering.py"


@pytest.fixture
def browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    api = SimpleNamespace(**runpy.run_path(str(BRIDGE)))
    api.session = api.Session()
    try:
        yield api
    finally:
        api.session.clear()


def test_browser_rejects_bad_audio_before_allocating_samples(browser) -> None:
    for data in (b"not a wav", wav_bytes(1, 2)[:-1]):
        browser.MIX.write_bytes(data)
        with pytest.raises(browser.InvalidFile):
            browser.check_audio(browser.MIX)


@pytest.mark.parametrize(
    ("channels", "rate", "local"),
    [(3, 44100, False), (3, 96000, False), (2, 96000, True)],
)
def test_browser_only_suggests_local_for_supported_channels(browser, channels: int, rate: int, local: bool) -> None:
    browser.MIX.write_bytes(wav_bytes(1, 2, channels=channels, rate=rate))
    reply = json.loads(browser.call(lambda: browser.check_audio(browser.MIX)))
    assert reply["local"] is local


@pytest.mark.parametrize("size", [None, 0xFFFFFFFF])
def test_browser_checks_wav_data_size_even_when_riff_looks_complete(browser, size: int | None) -> None:
    fmt, data, _ = parts_of(wav_bytes(2, seed=5, channels=2))
    chunks = [chunk(b"JUNK", b"abc"), fmt]
    browser.MIX.write_bytes(wave(b"RIFF", [*chunks, data], size=size))
    browser.check_audio(browser.MIX)
    browser.MIX.write_bytes(wave(b"RIFF", [*chunks, data[: -44100 * 4]], size=size))
    with pytest.raises(browser.InvalidFile, match="ends early"):
        browser.check_audio(browser.MIX)


def test_browser_checks_the_exact_frame_boundary(browser) -> None:
    def check(frames: int) -> dict:
        # Seek to the last frame instead of generating minutes of audio.
        with sf.SoundFile(str(browser.MIX), "w", 44100, 1, format="WAV", subtype="PCM_16") as out:
            out.seek(frames - 1)
            out.write(np.zeros(1))
        return json.loads(browser.call(lambda: browser.check_audio(browser.MIX)))

    assert check(600 * 44100) == {}
    over_browser = check(600 * 44100 + 1)
    assert "10 minutes" in over_browser["error"]
    assert over_browser["local"] is True
    assert check(900 * 44100)["local"] is True
    over_local = check(900 * 44100 + 1)
    assert "15 minutes" in over_local["error"]
    assert over_local["local"] is False


def test_browser_validates_profiles_and_preserves_saved_weights(browser) -> None:
    profile = browser.PROFILE
    profile.write_bytes(profile_bytes())
    original = mg.Profile.load(profile)
    weighted = replace(original, analyses=original.analyses * 2, reference_weights_levels=[1, 3])
    weighted.save(profile)
    check = browser.ROOT / "check"
    check.write_bytes(profile.read_bytes())
    assert browser.inspect_file(True) == {"count": 2}
    assert browser.load_profile(profile).reference_weights_levels == weighted.reference_weights_levels
    replace(original, analyses=original.analyses * 40).save(profile)
    with pytest.raises(browser.InvalidFile, match="39"):
        browser.load_profile(profile)
    check.write_bytes(b"{}")
    assert json.loads(browser.call(lambda: browser.inspect_file(True)))["code"] == 4107


def test_browser_does_not_offer_an_imported_profile_again(browser) -> None:
    browser.PROFILE.write_bytes(profile_bytes())
    browser.session.imported = True
    assert not browser.session.prepare_profile()["available"]


def test_browser_checks_the_last_reference_and_releases_the_others(browser) -> None:
    browser.MIX.write_bytes(wav_bytes(2, 1))
    for seed in (2, 3):
        browser.REF.write_bytes(wav_bytes(2, seed))
        browser.session.append()
        assert not browser.REF.exists()
    browser.REF.write_bytes(browser.MIX.read_bytes())
    assert json.loads(browser.call(browser.session.append))["code"] == 4005


@pytest.mark.parametrize("count", [1, 3])
def test_browser_results_and_details_match_direct_core(browser, count: int) -> None:
    browser.MIX.write_bytes(wav_bytes(3, 1, channels=2))
    refs = []
    for index in range(count):
        ref = Path(f"reference-{index}.wav")
        ref.write_bytes(wav_bytes(2, index + 2, channels=2))
        refs.append(ref)
        browser.REF.write_bytes(ref.read_bytes())
        if count > 1:
            browser.session.append()
    stages = []
    options = json.dumps({"eq_strength": 0.6, "float32": True, "dither": False})
    status = browser.session.master(options, stages.append)
    assert "exporting" in stages and "making_previews" in stages
    assert status["report"]["eq"]["frequencies_hz"]
    assert not browser.PROFILE.exists()
    mg.process(
        browser.MIX,
        refs[0] if count == 1 else mg.analyze(refs),
        [mg.pcm16("16.wav", dither=False), mg.pcm24("24.wav", dither=False)],
        config=mg.Config(eq_strength=0.6),
    )
    for bits in (16, 24):
        assert (browser.ROOT / f"wav{bits}.wav").read_bytes() == Path(f"{bits}.wav").read_bytes()
    assert sf.info(str(browser.ROOT / "wav32.wav")).subtype == "FLOAT"
    assert browser.session.prepare_profile()["available"]
    assert len(mg.Profile.load(browser.PROFILE).analyses) == count
    # The worker transfers the profile before it asks for loudness and peak measurements
    browser.PROFILE.unlink()
    details = browser.session.details()
    assert {"before", "after"} <= details["levels"].keys()
    assert not browser.PROFILE.exists()
    browser.session.clear()
    assert not list(browser.ROOT.iterdir())


@pytest.mark.parametrize("count", [1, 2])
def test_profile_write_failure_does_not_cost_the_master_or_measurements(browser, count: int) -> None:
    browser.MIX.write_bytes(wav_bytes(3, 1, channels=2))
    for index in range(count):
        browser.REF.write_bytes(wav_bytes(2, index + 2, channels=2))
        if count > 1:
            browser.session.append()
    options = json.dumps({"eq_strength": 1, "float32": False, "dither": False})
    with patch.object(mg.Profile, "save", side_effect=OSError("cannot write profile")) as save:
        browser.session.master(options, lambda _: None)
        save.assert_not_called()
        assert browser.MASTER.is_file()
        assert (browser.ROOT / "wav16.wav").is_file()
        with pytest.raises(OSError, match="cannot write profile"):
            browser.session.prepare_profile()
    assert set(browser.session.details()["levels"]) == {"before", "after"}


def test_only_the_official_browser_page_is_listed() -> None:
    pages = BRIDGE.parents[3] / "build" / "pages"
    if not (pages / "index.html").exists():
        pytest.skip("Run npm run build:pages to check the official page")

    address = "https://sergree.github.io/matchering-web/"
    html = (pages / "index.html").read_text(encoding="utf-8")
    assert "noindex" not in html and f'rel="canonical" href="{address}"' in html
    assert f'property="og:url" content="{address}"' in html
    assert 'name="twitter:card" content="summary_large_image"' in html
    for field in ("og:image", "twitter:image"):
        assert f'"{field}" content="{address}share.png"' in html
        assert f'"{field}:alt" content="' in html
    image = (pages / "share.png").read_bytes()
    assert image[:8] == b"\x89PNG\r\n\x1a\n"
    assert (int.from_bytes(image[16:20]), int.from_bytes(image[20:24])) == (1200, 630)
    sitemap = ET.parse(pages / "sitemap.xml")
    assert [loc.text for loc in sitemap.findall(".//{*}loc")] == [address]
    assert (pages / "third-party-notices.txt").stat().st_size > 0


def test_separate_static_builds() -> None:
    local = Path(matchering_web.__file__).parent / "static"
    browser = BRIDGE.parents[3] / "build" / "browser"
    if not (local / "index.html").exists() or not (browser / "index.html").exists():
        pytest.skip("Build both UI editions to test the static assets")

    def javascript(directory: Path) -> str:
        return "\n".join(asset.read_text(encoding="utf-8") for asset in (directory / "assets").glob("*.js"))

    installed = javascript(local)
    assert "/ui.json" in installed and "jsdelivr" not in installed
    assert not list(local.rglob("*.zip"))
    page = (browser / "index.html").read_text(encoding="utf-8")
    assert "./assets/" in page and "No installation required" in page
    assert "matchering-web#run-locally" in page
    for directory in (local, browser):
        html = (directory / "index.html").read_text(encoding="utf-8")
        assert "noindex" in html and "canonical" not in html and "og:image" not in html
        assert not (directory / "share.png").exists() and not (directory / "sitemap.xml").exists()
    (archive,) = (browser / "assets").glob("core-*.zip")
    with ZipFile(archive) as core:
        assert all(member.create_system == 3 for member in core.infolist())
        assert [p for p in core.namelist() if p.startswith("matchering_web/")] == ["matchering_web/wav.py"]
        for package in ("matchering", "matchering_lowess", "matchering_resampler"):
            (path,) = [p for p in core.namelist() if p.startswith(package + "-") and p.endswith("/licenses/LICENSE")]
            assert b"GNU GENERAL PUBLIC LICENSE" in core.read(path)
    static = javascript(browser)
    assert "cdn.jsdelivr.net/pyodide/" in static
    assert not any(url in static for url in ("/ui.json", "/api/v1/", "api.github.com", "cloudflareinsights.com"))

    libraries = (BRIDGE.parents[2] / "browser-libraries.txt").read_text(encoding="utf-8").strip()
    for folder, code in ((local, installed), (browser, static)):
        assert "https://sergree.github.io/matchering/docs/faq.html" in code
        assert "./third-party-notices.txt" in code
        assert not (folder / "bundled-licenses.json").exists()
        notices = (folder / "third-party-notices.txt").read_text(encoding="utf-8")
        assert (libraries in notices) == (folder == browser)
        for name in ("react ", "react-dom ", "scheduler ", "vite ", "rolldown ", "@fontsource/ubuntu "):
            assert name in notices
        assert "Copyright (c) Meta Platforms" in notices and "Canonical Ltd" in notices
        assert "GNU GENERAL PUBLIC LICENSE" in notices
        for component in ("Pyodide", "OpenBLAS", "mpg123", "LAME", "matchering-resampler", "matchering-lowess"):
            assert (component in notices) == (folder == browser)
