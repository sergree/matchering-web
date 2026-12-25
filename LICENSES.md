# Licenses and source code

Matchering Web is [GPL-3.0-or-later](LICENSE). Open **Help** and select **Licenses** for the notices shipped with your copy. Both editions include `third-party-notices.txt` next to `index.html`. The build reads the installed packages and the files in this repository. It makes no separate requests for licenses.

## Rebuild the app

Use the [Web source](https://github.com/sergree/matchering-web) at the tag matching your release. For development builds, use the commit you built. Keep [uv.lock](uv.lock) and [package-lock.json](frontend/package-lock.json) from that revision. With uv and Node.js 24 installed, run these commands from the repository root.

```sh
uv sync --locked
cd frontend
npm ci --ignore-scripts
npm run build
npm run build:browser
cd ..
uv build
```

- **Local** serves `src/matchering_web/static/` from the installed wheel. Python dependencies have their own license files in the installation, usually in `*.dist-info/`. In the [Docker image](Dockerfile), look under `/opt/venv/lib/python*/site-packages/` and `/usr/share/doc/`. SoundFile includes `_soundfile_data/COPYING` and `licensing/license_notes.md` for its native audio libraries.
- **Browser** serves `build/browser/`. Its `assets/core-*.zip` includes the Python sources and licenses of [Matchering](https://github.com/sergree/matchering), matchering-lowess and matchering-resampler. The notices identify the versions and their sources.

The client uses React, React DOM, Scheduler, Vite and Rolldown runtime helpers and the Ubuntu font. [The build](frontend/notices.ts) groups identical license texts and keeps every package name and version.

### Serve Browser

Follow the [build steps](#rebuild-the-app) above. For Browser alone, skip `npm run build` and `uv build`. From the repository root, serve the contents of `build/browser/` over HTTPS or test on localhost.

```sh
uv run --locked python -m http.server 8000 --bind 127.0.0.1 --directory build/browser
```

Open [http://127.0.0.1:8000/](http://127.0.0.1:8000/). The files also work under a subdirectory. Keep the directory structure intact and use a URL ending in `/`. Opening `index.html` directly with `file://` won't work. The first launch needs access to jsDelivr.

## Browser engine

The browser fetches [Pyodide 314.0.8](https://github.com/pyodide/pyodide/tree/314.0.8) and five Python wheels from jsDelivr. See the [download list and integrity hashes](frontend/src/browser/download.ts), [build settings](https://github.com/pyodide/pyodide/blob/314.0.8/Makefile.envs), [package sources and patches](https://github.com/pyodide/pyodide-recipes/tree/314-20260911/packages) and [library notices](frontend/browser-libraries.txt). You can inspect each wheel as a ZIP file.

The [SoundFile extension](https://github.com/pyodide/pyodide-recipes/tree/314-20260911/packages/soundfile) links these libraries into a WebAssembly module. Each recipe gives the source location and checksum.

| Library | Source and build recipe | License |
|---|---|---|
| libsndfile 1.2.0 | [libsndfile](https://github.com/pyodide/pyodide-recipes/blob/314-20260911/packages/libsndfile/meta.yaml) | [LGPL 2.1](https://opensource.org/license/lgpl-2-1) |
| LAME 3.100 | [libmp3lame](https://github.com/pyodide/pyodide-recipes/blob/314-20260911/packages/libmp3lame/meta.yaml) | [GNU Library GPL 2](https://spdx.org/licenses/LGPL-2.0-only.html) |
| mpg123 1.26.2 | [mpg123](https://github.com/emscripten-core/emscripten/blob/5.0.3/tools/ports/mpg123.py) | [LGPL 2.1](https://opensource.org/license/lgpl-2-1), see COPYING in the source archive |
| libFLAC 1.4.2 | [libflac](https://github.com/pyodide/pyodide-recipes/blob/314-20260911/packages/libflac/meta.yaml) | BSD-3-Clause |
| Opus 1.3.1 | [libopus](https://github.com/pyodide/pyodide-recipes/blob/314-20260911/packages/libopus/meta.yaml) | BSD-3-Clause |
| Ogg 1.3.5 | [ogg](https://github.com/emscripten-core/emscripten/blob/5.0.3/tools/ports/ogg.py) | BSD-3-Clause |
| Vorbis 1.3.7 | [vorbis](https://github.com/emscripten-core/emscripten/blob/5.0.3/tools/ports/vorbis.py) | BSD-3-Clause |

When changing a library version, update [the engine notices](frontend/browser-libraries.txt) and the version checks in [notices.ts](frontend/notices.ts) together. For each license reproduced in full, compare the text against the upstream file. Compute its SHA-256 from the UTF-8 text without the heading, using LF line endings, no trailing spaces or tabs, and no final newline.

### Replace a linked library

To run a modified library, work in your own checkout. Keep the official files unchanged. The following example replaces libsndfile.

1. Use x86-64 Linux with Emscripten 5.0.3, `pkg-config`, Python, CFFI, `wheel` and the Python headers from [xbuildenv-314.0.8.tar.gz](https://github.com/pyodide/pyodide/releases/download/314.0.8/xbuildenv-314.0.8.tar.gz). Use the [314-20260911 recipes](https://github.com/pyodide/pyodide-recipes/tree/314-20260911/packages) for sources and patches. Verify each archive before editing it. From the directory containing the extracted `xbuildenv`, set up a clean prefix.

```sh
export PYTHON_INCLUDE="$PWD/xbuildenv/pyodide-root/cpython/installs/python-3.14.2/include/python3.14"
export WASM_LIBRARY_DIR="$(mktemp -d)"
export CFLAGS="-O2 -g0 -fPIC -fwasm-exceptions -sSUPPORT_LONGJMP=wasm"
export CXXFLAGS="$CFLAGS"
embuilder build ogg vorbis mpg123 --pic
```

2. Run each recipe's `build.script` in a separate subshell in its source directory, in order from libFLAC to Opus, LAME and finally your modified libsndfile. For this standalone build, add `--host=i686-pc-linux-gnu --build=x86_64-pc-linux-gnu` to each `emconfigure ./configure` command. Before configuring libsndfile, run `export OPUS_CFLAGS="-I$WASM_LIBRARY_DIR/include/opus" OPUS_LIBS="-lopus"`. Check that the configure summary enables both external audio formats and MPEG. To identify your build, you can append a suffix to the string returned by `sf_version_string` in `src/sndfile.c`.
3. Apply the two [SoundFile 0.12.1 patches](https://github.com/pyodide/pyodide-recipes/tree/314-20260911/packages/soundfile/patches) in recipe order. Generate the binding in the patched source directory and link it against the new libraries.

```sh
python -c 'from soundfile_build import ffibuilder; ffibuilder.emit_c_code("binding.c")'
emcc $CFLAGS \
  -sSIDE_MODULE=2 -sEXPORTED_FUNCTIONS=_PyInit__soundfile \
  -I"$PYTHON_INCLUDE" -I"$WASM_LIBRARY_DIR/include" -L"$WASM_LIBRARY_DIR/lib" \
  -L"$(em-config CACHE)/sysroot/lib/wasm32-emscripten/pic" binding.c \
  -lsndfile -lmp3lame -lmpg123 -lopus -lFLAC -lvorbis -logg -o _soundfile.abi3.so
```

4. Copy the ten files listed in [download.ts](frontend/src/browser/download.ts) to your own static directory. Use `wheel unpack` on the SoundFile wheel, replace `_soundfile.abi3.so`, then use `wheel pack` to regenerate the wheel and its RECORD. In `pyodide-lock.json`, update `packages.soundfile.file_name` and `packages.soundfile.sha256` (hex).
5. In your copy of `download.ts`, point `base` at that directory's absolute URL with a trailing slash. Update the filename, byte count and `sha256-` value for the wheel and the updated lock. For each file, use `wc -c < FILE` and `openssl dgst -sha256 -binary FILE | openssl base64 -A`. Keep integrity checks enabled. Update the engine notices with your location. For a local patch, keep the upstream version and describe your changes below it.
6. Rebuild Browser and serve both directories on the same origin over HTTPS or localhost. Verify `sf.__libsndfile_version__` in [mastering.py](frontend/src/browser/mastering.py), then master a WAV using FLAC and MP3 references and download the result.
