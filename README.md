# Matchering Web

Master a mix in your browser. Pick a finished track you like, and [Matchering](https://github.com/sergree/matchering) will use it as a reference for loudness, tonal balance and stereo width.

## Docker

Install [Docker](https://docs.docker.com/get-started/get-docker/) and start it. The current [image](https://hub.docker.com/r/sergree/matchering-web/tags) is built for `linux/amd64`.

For a first install, open a terminal and run this command once. To replace an existing installation, see [Updating](#updating).

```sh
docker run -d -p 127.0.0.1:8360:8360 -v mgw-data:/app/data --name mgw-app --restart always sergree/matchering-web
```

Give the app a few seconds to start, then open [http://127.0.0.1:8360](http://127.0.0.1:8360) on the same computer.

1. Drop your mix onto **Target**.
2. Drop a finished track onto **Reference**. Processing starts as soon as both tracks are in.
3. Switch between **Original** and **Matchered** to compare the previews.
4. Download your master as a 16-bit or 24-bit WAV at 44.1 kHz. Save it before clicking **Make Another**. The app only shows the current result.

The app runs in the background and starts again when Docker restarts. To stop it, run `docker stop mgw-app`. To start it again, run `docker start mgw-app`.

## Updating

Use the refresh button next to the Web version to check for updates. To install a new release, follow the instructions for the way you started the app.

### Update with Python

Finish mastering and download the results you want to keep. Press Ctrl+C in the terminal running the app.

If you started the app with `uvx`, run this command to start the latest release.

```sh
uvx matchering-web@latest
```

If you installed the package with pip, run `python -m pip install --upgrade matchering-web` in the same environment, then restart `matchering-web`.

### Update with Docker

These commands replace the `mgw-app` container and reuse the `mgw-data` volume. If you used a different name, port or storage location, adjust the commands to match your setup.

Wait for any mix in progress to finish and download the results you want to keep. Run these commands one at a time. If a command fails, stop there.

```sh
docker pull sergree/matchering-web
docker stop mgw-app
docker rm mgw-app
docker run -d -p 127.0.0.1:8360:8360 -v mgw-data:/app/data --name mgw-app --restart always sergree/matchering-web
```

Give the app a few seconds to start, then reopen [http://127.0.0.1:8360](http://127.0.0.1:8360).

## Privacy

The browser sends both tracks to the computer running Matchering Web. With the setup above, that's your own computer. The app has no login. Keep it off the public internet.

Update checks are manual. Each time you check, your browser asks GitHub for the latest Web release. GitHub sees your IP address and the app's origin (scheme, host and port). Your browser compares versions locally. The request contains no audio, file names or installed versions.

Use an up-to-date Docker release. On [Docker Engine versions before 28](https://docs.docker.com/engine/network/port-publishing/), other devices on the same network segment may be able to reach a port bound to `127.0.0.1`.

**Matchering Box.** Running the app on another computer? Only do this on a trusted network. Replace `127.0.0.1` in both the command and the browser address with that computer's LAN address. Anyone who can reach the port can use the app.

---

[Licenses, source code and build instructions](https://github.com/sergree/matchering-web/blob/master/LICENSES.md) · [Support Matchering on Tribute](https://web.tribute.tg/d/e85)
