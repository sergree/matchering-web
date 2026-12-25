# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

# One Python for the stage that installs the package and for the image that runs it
ARG PYTHON=3.12-slim
ARG UV=0.13.15

# The tool that builds the wheel and installs the package
FROM ghcr.io/astral-sh/uv:${UV} AS uv

# The cassette: built from the sources, as CI builds it, and put into the package before its wheel is made
FROM node:24-slim AS interface
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY LICENSE pyproject.toml /
COPY frontend/ ./
RUN npm run build

# The package: the wheel from the sdist, installed with the runtime dependencies that uv.lock names
FROM python:${PYTHON} AS package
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
FROM python:${PYTHON}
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
