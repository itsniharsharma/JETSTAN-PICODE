# jetstan_ev_software

The vehicle software payload for Jetstan electric vehicles — the code
that actually runs on the vehicle's Raspberry Pi and defines its
behavior. Published independently of `jetstan-agent` (the OTA delivery
mechanism) and `jetstan-cli` (the engineer-facing deploy tool): this
package is versioned, released, and deployed on its own schedule,
never tied to either.

```
jetstan-agent        = OTA/runtime agent (MQTT, self-update, process supervision)
jetstan-cli          = engineer-facing deployment CLI
jetstan_ev_software   = this package - what the vehicle actually runs
```

Import name: `software`. Distribution name on PyPI: `jetstan_ev_software`.

## What's inside

- **Arduino firmware + OTA flashing** (`software.arduino_updates`) —
  compiles the shipped motor-controller sketch with `arduino-cli`,
  flashes it over USB serial with `avrdude`, and verifies the board's
  contents against what was just written before trusting it.
- **Sensors & telemetry** (`software.sensors`) — reads live pack
  voltage/temperature back from the Arduino, and forwards motor speed
  commands to it over the same serial connection.
- **State-of-charge prediction** (`software.soc`) — an ONNX-exported
  model + FastAPI service for estimating battery state of charge from
  telemetry.
- **Deployment DAG** (`software.deployment`) — the task graph that
  compiles, flashes, and starts telemetry in the correct order every
  time the vehicle software activates, with real skip logic (not a
  blind cache) so nothing gets reflashed unnecessarily.
- **MQTT command extension point** (`software.handlers`) — this
  package's own custom MQTT commands, merged automatically into
  `jetstan-agent`'s router without `jetstan-agent` ever needing to know
  this package exists.

## How it gets onto a vehicle

```
jetstan deploy --release X --batch <batch>
    -> cloud-logics validates jetstan_ev_software==X on PyPI
    -> MQTT: {"type": "software.available", "version": "X"}
    -> jetstan-agent on the Pi -> software.handlers
    -> pip install --upgrade jetstan_ev_software==X
    -> restart -> deployment DAG compiles, flashes, and verifies
```

Not installed by hand in production — see `jetstan-agent`'s own
`jetstan-agent-install` for how a fresh Pi gets this package onto it in
the first place.

## Local development

```bash
cd software
pip install -e ".[dev,soh]"
pip install -e ./testbench
pytest
```

`ARDUINO_ENABLED=false` by default — Arduino compile/flash/telemetry
are opt-in via environment variable (see `.env.example`), so running
the test suite or importing this package never requires real hardware
to be attached.

`[soh]` (tensorflow-cpu/scikit-learn/scipy) is needed for the full suite
to pass — `tests/test_soh_scaler.py` unpickles the real, shipped
`feature_scaler.pkl`, and `pickle.load()` needs `sklearn` importable to
reconstruct it regardless of which attributes get read afterward. It is
never a production dependency — see `[project.optional-dependencies]`
in `pyproject.toml`.

`testbench/` is a separate, small, pip-installable package
(`testbench/pyproject.toml`, distribution name `jetstan-testbench`) —
the software-in-the-loop harness `tests/hardware_sim/` and
`tests/system/` drive against the real serial-telemetry code path. It
is deliberately **not** a subpackage of `software`: it depends on
`jetstan_ev_software` (to exercise its real code), never the other way
around, and it is never installed into the production runtime image.
See `testbench/testbench/__init__.py`'s own docstring for the full
reasoning.

## Docker (Phase 1)

**Status: this is a new, additional distribution path. It does not
replace PyPI, and nothing on a Raspberry Pi consumes this image yet.**

- **PyPI remains fully supported and unchanged.** `jetstan deploy` /
  `jetstan-agent`'s OTA loop still update this package via
  `pip install --no-deps --upgrade` over MQTT, exactly as before. See the
  "How it gets onto a vehicle" section above — that flow is untouched.
- **The OTA Agent (`jetstan-agent`) has NOT been migrated.** It knows
  nothing about this image, does not pull it, and does not run it. That
  integration is a later phase.
- **This phase's only goal**: prove `software` is independently
  buildable, testable, and publishable as a Docker image, so Docker can
  be validated on its own before anything downstream (cloud-logics,
  jetstan-agent) is changed to use it.

### Image naming

```
ghcr.io/<GITHUB_OWNER>/jetstan-edge:<VERSION>
```

`<VERSION>` always comes from this directory's own `pyproject.toml`
(`[project] version`) — the same single source of truth the PyPI release
already uses. There is no second version source, and no `latest` tag is
published; a specific version tag is the only deployment identifier.

### Build locally

```bash
cd software
docker build --target runtime -t jetstan-edge:0.1.12 .
```

(Replace `0.1.12` with whatever `pyproject.toml` currently says.)

### Run it locally

```bash
docker run --rm -p 8000:8000 jetstan-edge:0.1.12
curl http://localhost:8000/soc/status
```

Configuration arrives via environment variables only (`docker run -e
VAR=value ...` or `--env-file`) — no `.env` file is ever baked into the
image. See `software/_dotenv.py`: real process environment variables
always win over any file, and both file-based sources it tries are
absent-safe, so a container with neither is exactly as valid a runtime as
a systemd-launched process reading `/etc/jetstan/agent.env`.

### Run the test suite against the image

The Dockerfile's `test` stage installs this package's own `[dev,soh]`
extras (from `pyproject.toml`, never duplicated in the Dockerfile),
installs the separate `testbench` package (`testbench/pyproject.toml` —
see "Local development" above), and runs the existing `pytest` suite as
part of the build itself — a failing test fails the build:

```bash
docker build --target test -t jetstan-edge:test-gate .
```

### Build for ARM64 (the Raspberry Pi target)

```bash
docker buildx build --platform linux/arm64 --target runtime -t jetstan-edge:0.1.12 .
```

Requires Docker Buildx (bundled with modern Docker Desktop/Engine) and,
when cross-building from an amd64 machine, QEMU emulation
(`docker run --privileged --rm tonistiigi/binfmt --install arm64`, or
`docker/setup-qemu-action` in CI — already wired into the GitHub Actions
workflow below). Docker Desktop/Engine is never required *on* the
Raspberry Pi itself for this phase — only wherever the image is built.

### Smoke test

```bash
python docker/smoke_test.py jetstan-edge:0.1.12
```

Starts the image as a container, polls the existing `GET /soc/status`
endpoint until it reports the ONNX model loaded, checks the dashboard's
root page responds, then tears the container down.

### GitHub Actions

`.github/workflows/docker-publish.yml` builds the `test` stage (gate),
builds+smoke-tests a local `linux/amd64` image, then — if both pass —
cross-builds `linux/arm64` via Buildx/QEMU and pushes it to
`ghcr.io/<owner>/jetstan-edge:<version>` using the repository's own
`GITHUB_TOKEN` (no separate PAT). It fires on `workflow_dispatch` or a
push to `main` that changes `software/pyproject.toml` — this repository
has no pre-existing GitHub Release/tag convention, so the workflow
mirrors the same "a release is the version field changing" signal
`jetstan_deploy.py` already treats as authoritative for PyPI. The
resulting image's digest is written to the workflow's job summary for
later reference.

**GHCR package visibility**: keep `jetstan-edge` **private** — this is a
GitHub package-settings toggle (Packages → jetstan-edge → Package
settings → Change visibility), not something this workflow's YAML can
fully guarantee on its own. Verify it after the first publish.

### Container entrypoint — why `software.test.server:app`

This package has no single "vehicle software daemon" of its own today:
its real Arduino compile/flash/telemetry logic
(`software.deployment.run_deployment_dag()`) is imported and invoked by
`jetstan_agent`'s own process at startup, not run standalone; and
`software.cli:main` (the `jetstan-ev` console script) is a one-shot
diagnostic CLI (`test-motor`), not a long-running server. The one
standalone, runnable application this package actually provides is
`software.test.server:app` — the FastAPI telemetry dashboard already
deployed today via `software/test/jetstan-dashboard.service`
(systemd + uvicorn). The container's `CMD` runs that same command
unchanged; nothing here is an invented module.
