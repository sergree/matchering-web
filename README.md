# Matchering Web

[![License](https://img.shields.io/pypi/l/matchering-web)](https://github.com/sergree/matchering-web/blob/master/LICENSE)
[![PyPI](https://img.shields.io/pypi/v/matchering-web)](https://pypi.org/project/matchering-web/)
[![Python versions](https://img.shields.io/pypi/pyversions/matchering-web)](https://pypi.org/project/matchering-web/)
[![Powered by Matchering](https://raw.githubusercontent.com/sergree/matchering/master/images/powered-by-matchering.svg)](https://github.com/sergree/matchering)

Free, open source audio mastering. Pick a [reference track](https://sergree.github.io/matchering/docs/reference.html) with the sound you want. [Matchering](https://github.com/sergree/matchering) uses it as a guide for loudness, tonal balance and stereo width.

- **[Master in your browser](https://sergree.github.io/matchering-web/)** without installing anything. Your audio stays on your device.
- **[Run locally](#run-locally)** for longer tracks or to master one album with another.

## How it works

1. Drop your mix on the left reel.
2. Drop your reference on the right.
3. Press **Master**.

Switch between **A** (original) and **B** (mastered) as you listen. Download your 16-bit and 24-bit WAVs at 44.1 kHz.

Making an album? In Local, drop all your mixes on the left and all your references on the right. Matchering gives each reference equal weight and masters each mix in turn. Grab the first WAV while the rest are cooking, or download the album as a ZIP.

## Browser or Local?

| | Browser | Local (defaults) |
|---|---|---|
| Setup | Open a tab | uvx or Docker |
| Tracks | 1 mix, up to 3 references | Up to 40 files total |
| Per track | 10 min, 256 MiB | 15 min, 256 MiB |
| Results | Save before closing or refreshing | Download within an hour |

Both take WAV, FLAC and MP3. For Browser, use mono or stereo at 44.1 or 48 kHz. A pair of five-minute stereo tracks used about 2.5 GB of memory in Chrome on Windows. See **Help** for more examples.

Like the sound? Save a reference profile in **Details**. Next time, drop the `.mgprofile` file on the right in either edition.

You'll also find earlier versions of Matchering in [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) and the [community node for ComfyUI](https://github.com/MuziekMagie/ComfyUI-Matchering) (archived).

## Run locally

[Check file limits](#browser-or-local) or [see how to master your first track](#how-it-works).

### Python with uvx

[Install uv](https://docs.astral.sh/uv/getting-started/installation/), then run this in a terminal.

```sh
uvx matchering-web
```

Your browser opens automatically. Keep the terminal open while you work. Save your masters before pressing Ctrl+C to stop the app.

### Docker

[Install Docker](https://docs.docker.com/get-started/get-docker/) and start it. The [image](https://hub.docker.com/r/sergree/matchering-web/tags) supports Linux containers on amd64 and arm64. Already have a container? [Update it](#update-with-docker).

```sh
docker run -d -p 127.0.0.1:8360:8360 -v mgw-data:/app/data --name mgw-app --restart always sergree/matchering-web
```

Open [http://127.0.0.1:8360](http://127.0.0.1:8360) on the same computer. Use `docker stop mgw-app` and `docker start mgw-app` to stop and start it.

In our tests, a five-minute stereo pair used about 1.5 GiB of RAM in Docker. Three mixes and two references peaked just under 2 GiB. Allow extra memory and disk space for longer tracks, WAVs and the ZIP.

**Matchering Box.** To run the app on another computer, use the [Compose example](https://github.com/sergree/matchering-web/blob/master/compose.example.yml). Set both the published address and `MGW_ALLOWED_HOST` to that computer's LAN address and port. Use a trusted network only. Anyone who can reach the app can use it.

## Updating

In Local, use the refresh button next to the Web version to check for updates. Finish any jobs and save your masters before restarting. Sessions end when the app stops.

### Update with Python

Press Ctrl+C in the terminal, then run the latest version.

```sh
uvx matchering-web@latest
```

If you installed with pip, run `python -m pip install --upgrade matchering-web` in the same environment, then restart `matchering-web`.

### Update with Docker

These commands replace the container and keep the `mgw-data` volume. Adjust any custom settings first. Run one command at a time and stop if one fails.

```sh
docker pull sergree/matchering-web
docker stop mgw-app
docker rm mgw-app
docker run -d -p 127.0.0.1:8360:8360 -v mgw-data:/app/data --name mgw-app --restart always sergree/matchering-web
```

Reopen [http://127.0.0.1:8360](http://127.0.0.1:8360). When upgrading from 0.1.x, the app clears its old temporary files.

## Privacy

**Browser.** [GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages#data-collection) serves the app. Your browser downloads the WebAssembly runtime and its packages from [jsDelivr](https://www.jsdelivr.com/terms/privacy-policy). Both hosts receive normal web requests, including your IP address. Your tracks, file names and metadata stay on your device. Once the engine loads, you can master offline in that tab.

**Local.** Audio goes to the computer running the app. With the commands above, that's your own computer. Keep the app off the public internet. It has no login. Use an up-to-date Docker release to avoid [older versions exposing local ports](https://docs.docker.com/engine/network/port-publishing/).

Only a manual update check contacts GitHub for the latest release. GitHub sees your IP address and the app's origin. Your browser compares versions locally. The request contains no audio, file names or installed versions.

Neither edition uses analytics. External links open other sites.

## Developers

Read the [contributing guide](https://github.com/sergree/matchering-web/blob/master/CONTRIBUTING.md) and [changelog](https://github.com/sergree/matchering-web/blob/master/CHANGELOG.md).

[Build Browser from source](https://github.com/sergree/matchering-web/blob/master/LICENSES.md#serve-browser) or [master a track with the Local API](https://github.com/sergree/matchering-web/blob/master/API.md). With Local running, download the OpenAPI schema for Postman.

```sh
curl -fsS http://127.0.0.1:8360/openapi.json -o matchering-web.json
```

---

**[Support Matchering on Tribute](https://web.tribute.tg/d/e85)**

[Licenses and source code](https://github.com/sergree/matchering-web/blob/master/LICENSES.md)
