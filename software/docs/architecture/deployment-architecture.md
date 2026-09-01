# Deployment Architecture

## Two independent update mechanisms

This project has **two separate OTA pipelines**, not one:

1. **Software update** (`handlers.py` → `updater.py`): MQTT
   `software.available` → `pip install --no-deps --upgrade
   jetstan_ev_software==<version>` → **process restart**
   (`os._exit(0)`, relies on systemd's `Restart=always` +
   `jetstan-agent`'s own `_run_deployment_pipeline()` hook to reactivate)
   — deliberately install-then-restart, not install-then-activate, since
   an already-imported module never re-reads changed code on disk
   without a fresh interpreter.
2. **Firmware update** (`deployment/pipeline.py`'s DAG): compile via
   `arduino-cli` → flash via `avrdude` → verify → start serial telemetry.
   Runs on every `jetstan-agent` process start (via the DAG), independent
   of whether a software update just happened.

Both are policy-separate from transport: `handlers.py` decides *when*
(a policy question), `updater.py` does the actual pip mechanics
(transport), and activation is systemd's job, not either module's.

## Docker

The image **is** the production runtime, not a separate code path (see
`Dockerfile`'s own extensive comments). Three stages: `builder` (build
the wheel from `pyproject.toml`, now reading `src/software` per this
migration's layout change), `test` (gate — runs the real pytest suite,
including the new `hardware_sim` tier, inside the image before anything
ships), `runtime` (dependency layer cached separately from the
application layer — see `docker-runtime-requirements.txt`'s own
docstring for why).

Hardware dependencies (`pyserial`, the whole Arduino toolchain) are
**never installed in the runtime image** — this container has no USB
device to talk to, `ARDUINO_ENABLED` stays at its documented default
(`false`). This is the same production/simulation split described in
[hardware-abstraction.md](hardware-abstraction.md), just expressed at
the packaging level: the `arduino` extra is opt-in, never forced.

## Deployment DAG (`deployment/dag.py`)

A small, genuinely hardware-agnostic task graph (`Task`,
`run_dag`, topological sort) — zero imports of `pyserial`, `subprocess`
targeting hardware, or anything device-specific. `deployment/pipeline.py`
is the composition root that wires concrete, hardware-facing tasks into
it. Adding a future board means adding tasks there, never touching
`dag.py`.

## What did NOT change in this migration

The Docker build's `COPY` target changed (`software` → `src`, matching
the new layout); nothing about the multi-stage structure, the
dependency-layer caching, or the test-stage gate changed.
