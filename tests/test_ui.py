# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""The local app serves its own UI, without changing the public API."""

import re
from importlib.metadata import version
from pathlib import Path

import pytest

import matchering_web

from .helpers import Server


def test_ui_reads_the_installed_versions_and_file_limit(server: Server) -> None:
    response = server.client.get("/ui.json")
    assert response.json() == {
        "core": version("matchering"),
        "web": version("matchering-web"),
        "max_files": 8,
        "installation": None,
    }
    assert response.headers["cache-control"] == "no-store"


def test_built_ui_and_its_assets_are_available_locally(server: Server) -> None:
    if not Path(matchering_web.__file__).with_name("static").is_dir():
        pytest.skip("Run npm run build in frontend to test the UI")
    home = server.client.get("/")
    assert home.status_code == 200 and '<html lang="en">' in home.text
    assert "default-src 'self'" in home.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in home.headers["content-security-policy"]
    directives = home.headers["content-security-policy"].split("; ")
    assert [rule for rule in directives if rule.startswith("connect-src")] == [
        "connect-src 'self' https://api.github.com/repos/sergree/matchering-web/releases/latest"
    ]
    assert home.headers["referrer-policy"] == "no-referrer"
    index = server.client.get("/index.html")
    assert index.status_code == 200 and index.content == home.content
    for header in ("content-security-policy", "referrer-policy", "cache-control"):
        assert index.headers[header] == home.headers[header]
    urls = re.findall(r'(?:href|src)="([^"]+)"', home.text)
    assert any(url.endswith(".js") for url in urls) and any(url.endswith(".css") for url in urls)
    for url in urls:
        assert url.startswith("/") and not url.startswith("//")
        response = server.client.get(url)
        assert response.status_code == 200 and response.content
        if url.endswith(".css"):
            assets = re.findall(r'url\(["\']?(/assets/[^)"\']+)', response.text)
            assert any(path.endswith(".woff2") for path in assets)
            assert any(path.endswith(".svg") for path in assets)
            for path in assets:
                assert server.client.get(path).status_code == 200
    assert server.client.get("/jobs.py").status_code == 404
    notices = server.client.get("/third-party-notices.txt")
    assert notices.status_code == 200 and notices.headers["content-type"].startswith("text/plain")
    assert "GNU GENERAL PUBLIC LICENSE" in notices.text and "Pyodide" not in notices.text
    assert server.client.get("/api/v1/nothing").status_code == 404
