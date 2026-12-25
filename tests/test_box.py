# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""A Matchering Box on a trusted network: the one address that it answers to, and all that stays shut."""

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi.testclient import TestClient

from matchering_web.app import API
from matchering_web.settings import Settings

from .helpers import MARKER, Api, Server, assert_download, master_directly, serve, wav_bytes

LOCAL = "Reach Matchering Web by 127.0.0.1, localhost, or [::1]"
# The address of a device on a trusted network, given as a number and as a name
ADDRESSES = ["192.168.1.10:8360", "nas.local:8360"]
KINDS = ("wav16", "wav24", "preview_target", "preview_result")


class Box(NamedTuple):
    server: Server
    address: str


@pytest.fixture(params=ADDRESSES)
def box(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Box]:
    """A server that devices of a trusted network reach by the one address that it is allowed."""
    with contextlib.contextmanager(serve)(tmp_path, allowed_host=request.param) as server:
        yield Box(server, request.param)


def test_a_page_at_the_allowed_address_opens_a_session_and_so_does_a_script_without_origin(box: Box) -> None:
    headers = {**MARKER, "Host": box.address}
    page = box.server.client.post(f"{API}/session", headers=headers | {"Origin": f"http://{box.address}"})
    script = box.server.client.post(f"{API}/session", headers=headers)
    # Host names know no case
    named = box.server.client.post(f"{API}/session", headers=headers | {"Host": box.address.upper()})
    assert (page.status_code, script.status_code, named.status_code) == (200, 200, 200)
    assert page.headers["set-cookie"].endswith("; HttpOnly; Path=/; SameSite=strict")


def test_the_box_still_refuses_other_hosts_foreign_pages_and_unmarked_posts(box: Box) -> None:
    client = box.server.client
    refused = {"code": "invalid_host", "message": f"{LOCAL}, or by {box.address}"}
    for host in (
        "evil.com",
        "192.168.1.11:8360",
        "127.0.0.1.evil.com",
        box.address + "0",
        box.address + ":80",
        box.address[:-1],
    ):
        response = client.get(f"{API}/jobs/any", headers={"Host": host})
        assert (response.status_code, response.json()) == (400, refused), host
    foreign = {"code": "origin_not_allowed", "message": "Only the Matchering Web page itself may call this API"}
    for origin in ("http://evil.com", "null", f"https://{box.address}", f"http://{box.address}/"):
        response = client.post(f"{API}/session", headers={**MARKER, "Host": box.address, "Origin": origin})
        assert (response.status_code, response.json()) == (403, foreign), origin
    unmarked = {"code": "marker_required", "message": "Send the X-Matchering: 1 header with every POST request"}
    for marker in ({}, {"X-Matchering": "yes"}):
        response = client.post(f"{API}/session", headers={"Host": box.address, **marker})
        assert (response.status_code, response.json()) == (403, unmarked), marker


def test_a_browser_at_the_box_uploads_masters_and_downloads_what_the_library_makes(box: Box, tmp_path: Path) -> None:
    browser = TestClient(box.server.app, base_url=f"http://{box.address}")
    api = Api(browser)
    mix, reference = wav_bytes(4, seed=1), wav_bytes(4, seed=2)
    left, right = api.upload("mix.wav", mix), api.upload("reference.wav", reference)
    job_id = api.start(left["file_id"], right["file_id"])["job_id"]
    status = api.settled(job_id)
    assert status["state"] == "done"
    (item,) = status["items"]
    files, _ = master_directly(tmp_path / "direct", mix, reference)
    for kind in KINDS:
        assert_download(browser.get(item[kind]), files[kind], kind)
    # The page of the cassette is served there as well, with its protection
    home = browser.get("/", headers={"Host": box.address})
    assert home.status_code == 200 and "default-src 'self'" in home.headers["content-security-policy"]
    # And the same server still answers this computer by loopback
    assert Api(box.server.client).upload("mix.wav", mix)["format"] == "WAV"


@pytest.mark.parametrize("host", ["nas.local", "[fd00::10]"])
def test_the_box_accepts_http_with_or_without_the_explicit_default_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.setenv("MGW_ALLOWED_HOST", f"{host}:80")
    with contextlib.contextmanager(serve)(tmp_path, allowed_host=Settings.from_env().allowed_host) as server:
        browser = {**MARKER, "Host": host, "Origin": f"http://{host}"}
        assert server.client.post(f"{API}/session", headers=browser).status_code == 200
        assert server.client.post(f"{API}/session", headers={**MARKER, "Host": f"{host}:80"}).status_code == 200
        assert server.client.get("/", headers={"Host": f"{host}:8080"}).status_code == 400
        foreign = browser | {"Origin": f"http://{host}:8080"}
        assert server.client.post(f"{API}/session", headers=foreign).status_code == 403


def test_without_an_allowed_address_the_network_is_refused_as_before(server: Server) -> None:
    response = server.client.post(f"{API}/session", headers={**MARKER, "Host": "192.168.1.10:8360"})
    assert (response.status_code, response.json()) == (400, {"code": "invalid_host", "message": LOCAL})


@pytest.mark.parametrize(
    ("value", "read"),
    [
        ("", None),
        ("  ", None),
        ("192.168.1.10:8360", "192.168.1.10:8360"),
        ("nas.local", "nas.local"),
        (" NAS.Local:8360 ", "nas.local:8360"),
        ("nas.local:08360", "nas.local:8360"),
        ("[fd00::10]:8360", "[fd00::10]:8360"),
    ],
)
def test_the_allowed_address_comes_from_the_environment_as_it_is_typed(
    monkeypatch: pytest.MonkeyPatch, value: str, read: str | None
) -> None:
    monkeypatch.setenv("MGW_ALLOWED_HOST", value)
    assert Settings.from_env().allowed_host == read


@pytest.mark.parametrize(
    "value",
    [
        "http://192.168.1.10:8360",
        "192.168.1.10:8360/",
        "192.168.1.10:8360/track",
        "192.168.1.10:8360:1",
        "192.168.1.10:soon",
        "192.168.1.10:0",
        "user@192.168.1.10:8360",
        "192.168.1.10:8360?x",
        "192.168.1.10:8360#x",
        "nas local:8360",
        "nas.local:",
        "nas\\local",
        "fd00::10",
        "..",
    ],
)
def test_an_allowed_address_that_is_no_host_with_an_optional_port_is_refused_at_start(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("MGW_ALLOWED_HOST", value)
    with pytest.raises(ValueError, match="MGW_ALLOWED_HOST must be a host name with an optional port"):
        Settings.from_env()
