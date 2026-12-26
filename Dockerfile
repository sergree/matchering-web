# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

# Pin the multi-platform indexes so both architectures use the same release of each base
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS base

# The tool that builds the wheel and installs the package
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

# The cassette: built from the sources, as CI builds it, and put into the package before its wheel is made
FROM --platform=$BUILDPLATFORM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS interface
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY LICENSE pyproject.toml /
COPY frontend/ ./
RUN npm run build

# The package: the wheel from the sdist, installed with the runtime dependencies that uv.lock names
FROM base AS package
COPY --from=uv /uv /uvx /bin/
# Git fetches the three packages of the library at the revision that uv.lock names
RUN apt-get update \
 && apt-get install --yes --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src/ src/
COPY --from=interface /src/matchering_web/static/ src/matchering_web/static/
RUN uv build \
 && uv export --locked --no-dev --no-emit-project --no-header --no-annotate --output-file runtime.txt \
 && uv venv /opt/venv \
 && VIRTUAL_ENV=/opt/venv UV_COMPILE_BYTECODE=1 uv pip install --no-cache -r runtime.txt dist/*.whl

# The image: Python with the package. The wheel of SoundFile brings its own libsndfile, which reads WAV, FLAC,
# and MP3. No sources, Git, Node, tests, or tools to build with
FROM base
RUN groupadd --gid 1000 matchering \
 && useradd --uid 1000 --gid matchering --home-dir /app --no-create-home --shell /usr/sbin/nologin matchering \
 && mkdir --parents /app/data \
 && chown matchering:matchering /app/data
WORKDIR /app
COPY --from=package /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    MGW_DATA_DIR=/app/data \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
EXPOSE 8360
# Only volume preparation needs root. The server and its workers run as matchering.
CMD ["python", "-m", "matchering_web.docker"]
