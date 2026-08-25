# syntax=docker/dockerfile:1

# Jetstan vehicle software (jetstan_ev_software) - Phase 1 Docker artifact.
#
# This is a NEW, additional distribution path alongside the existing PyPI
# release (jetstan-cli/jetstan_cli/jetstan_deploy.py --package software).
# It does not replace it, and nothing on a Raspberry Pi consumes this image
# yet - jetstan-agent still updates itself and this package via
# `pip install --no-deps --upgrade` over MQTT/PyPI exactly as it always
# has. See software/README.md's "Docker (Phase 1)" section for the full
# picture and what is deliberately NOT done here yet.
#
# Base image: python:3.12-slim (Debian, glibc) - not alpine, and not 3.11
# despite pyproject.toml's own `requires-python = ">=3.11"`. Verified by
# an actual failed build against python:3.11-slim: pip's resolver reports
# numpy==2.5.1 (an exact pin in pyproject.toml's unconditional
# dependencies) itself declares `Requires-Python >=3.12` on PyPI - a
# floor stricter than this package's own declared minimum, and Python
# 3.11 simply cannot install it. 3.12 is the lowest version that
# satisfies both constraints at once. onnxruntime (also an unconditional
# dependency) does not publish musllinux/Alpine wheels, only manylinux
# (glibc); an Alpine base would force a from-source onnxruntime build,
# which is slow, fragile, and unnecessary. python:3.12-slim has official
# multi-arch manifests including linux/arm64, matching the Raspberry Pi
# target:
#   docker buildx build --platform linux/arm64 --target runtime -t <ref> .
#
# Dependency source of truth: pyproject.toml in this directory, exactly as
# the existing PyPI release already uses (jetstan_deploy.py's own
# `python -m build --wheel`). This Dockerfile builds that SAME wheel and
# pip installs it. The runtime stage's third-party dependency versions ARE
# duplicated once, in docker-runtime-requirements.txt (see that file's own
# header comment for why - build-layer caching, not drift-tolerance) -
# test_docker_runtime_requirements.py (software/tests/) keeps it and
# pyproject.toml from silently diverging, the same pattern already used
# for PYSERIAL_REQUIREMENT in software/deployment/dependencies.py. The
# `arduino` extra (pyserial) is deliberately never installed in the
# runtime stage: this container has no USB serial device to talk to, and
# ARDUINO_ENABLED stays at its documented default (false) - see
# software/arduino_updates/config.py.

# -----------------------------------------------------------------------
# Stage 1: builder - build the wheel from the authoritative pyproject.toml
# -----------------------------------------------------------------------
FROM python:3.12-slim AS builder

WORKDIR /build

RUN pip install --no-cache-dir --upgrade build

# Only what `python -m build --wheel` actually needs: pyproject.toml
# declares `readme = "README.md"`, so that must come along too, plus the
# package source itself. Test files, dist/build artifacts, and dev-only
# files are excluded from the build context entirely via .dockerignore.
COPY pyproject.toml README.md ./
COPY software ./software

RUN python -m build --wheel

# -----------------------------------------------------------------------
# Stage 2: test - installs the just-built wheel's own [dev] extra (read
# from pyproject.toml, never duplicated here) and runs the existing test
# suite against it. Never shipped - only built to gate the runtime image:
#   docker build --target test .
# A failing test fails this RUN instruction, which fails the whole build.
# ARDUINO_ENABLED is left unset (defaults to false, see
# software/README.md: "running the test suite ... never requires real
# hardware to be attached").
# -----------------------------------------------------------------------
FROM builder AS test

COPY tests ./tests
RUN pip install --no-cache-dir ".[dev]"
RUN python -m pytest -q

# -----------------------------------------------------------------------
# Stage 3: runtime - only the built wheel and its unconditional
# dependencies (python-dotenv, fastapi, uvicorn, numpy, onnxruntime) - no
# build tooling, no test tooling, no [arduino]/[dev] extras.
# -----------------------------------------------------------------------
FROM python:3.12-slim AS runtime

# Dedicated, unprivileged, home-less account - mirrors jetstan-agent's own
# installer.py convention (`useradd --system --no-create-home`) for the
# same reason: this process needs no home directory and should never run
# as root. Non-root is fully compatible with what this container actually
# does (serve software.test.server:app - the FastAPI telemetry dashboard +
# mounted SOC inference router): it never opens a USB serial device, never
# binds a port below 1024, and never writes outside its own process memory
# at runtime. There is no hardware/runtime requirement forcing root here.
RUN useradd --system --no-create-home --uid 1000 jetstan

WORKDIR /app

# Dependency layer, isolated from application source and from the built
# wheel: copied and installed from docker-runtime-requirements.txt, a
# small file pinned EXACTLY like pyproject.toml's own `dependencies` list
# (see that file's own header comment) but whose bytes change ONLY when a
# pinned version actually changes - never on an application-code-only
# edit. That matters because the wheel built by the `builder` stage above
# embeds the actual application source, so its own bytes (and therefore
# the COPY below) change on EVERY build that touches software/software/,
# even ones that touch zero dependencies. Installing dependencies here,
# from a file that does not change alongside the wheel, is what lets
# Docker cache this layer - the ~1500s numpy/onnxruntime/fastapi/uvicorn
# install - across ordinary application edits instead of re-running it on
# every single build.
COPY docker-runtime-requirements.txt /tmp/docker-runtime-requirements.txt
RUN pip install --no-cache-dir -r /tmp/docker-runtime-requirements.txt \
    && rm -f /tmp/docker-runtime-requirements.txt

COPY --from=builder /build/dist/*.whl /tmp/
# --no-deps: every dependency this wheel declares was already installed,
# pinned identically, by the layer above. Re-resolving them here would
# re-run pip's dependency resolver on every build regardless of the layer
# above's cache state, defeating the point of splitting them out at all -
# this step now only ever unpacks this project's own (small) source.
RUN pip install --no-cache-dir --no-deps /tmp/*.whl && rm -rf /tmp/*.whl

# Runtime configuration arrives through environment variables only - no
# .env file is ever copied into this image and no secret is baked in. See
# software/_dotenv.py: real process env vars always win, and both
# file-based sources it tries (/etc/jetstan/agent.env, a local .env) are
# absent-safe by design - a container with neither is exactly as valid a
# runtime as a systemd-launched process that has one.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER jetstan

EXPOSE 8000

# software.test.server:app is the ONE standalone, runnable application
# this package provides today - not an invented module. It is the exact
# command software/software/test/jetstan-dashboard.service already runs
# in production via systemd+uvicorn (mounts software.soc.api's router,
# serves software/frontend/index.html, loads the packaged ONNX model at
# startup). software.cli:main (the `jetstan-ev` console script) is a
# one-shot diagnostic CLI (`test-motor`), not a daemon, and is not what
# this image runs. See software/README.md for the full reasoning.
CMD ["uvicorn", "software.test.server:app", "--host", "0.0.0.0", "--port", "8000"]
