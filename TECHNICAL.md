# Jetstan OTA Agent — Technical Architecture Document

**Audience:** engineering leadership evaluating this system for production
fleet use (e.g. a new CTO reviewing what they're inheriting or acquiring).

**Scope:** everything in this repository — the OTA agent itself, the
Arduino firmware sub-pipeline, the release tooling, and the production
hardening built into all three. Nothing summarized away.

---

## Table of contents

1. [Executive summary](#1-executive-summary)
2. [System architecture](#2-system-architecture)
3. [Component reference](#3-component-reference)
4. [Technical use case — internal sequence flows](#4-technical-use-case--internal-sequence-flows)
5. [Utility use case — how people actually use this](#5-utility-use-case--how-people-actually-use-this)
6. [Security model & production hardening](#6-security-model--production-hardening)
7. [Configuration reference](#7-configuration-reference)
8. [Testing strategy](#8-testing-strategy)
9. [Known limitations & accepted risk](#9-known-limitations--accepted-risk)
10. [Repository layout reference](#10-repository-layout-reference)

---

## 1. Executive summary

Jetstan Agent is a self-updating daemon that runs on a Raspberry Pi (or,
by design, any future Linux-based automotive compute target) and keeps
two things current, automatically, over the internet:

1. **Its own code** — pulled from PyPI, triggered by an MQTT message.
2. **Firmware on an attached Arduino** — compiled and flashed on-device,
   triggered by the same code update, no separate mechanism.

There is no bespoke artifact server, no custom binary-diffing protocol,
and no proprietary update format. The update *mechanism* is the same
infrastructure every Python developer already trusts (`pip`, PyPI, a
standard MQTT broker) — the engineering effort went into making that
combination **safe to run unattended, on hardware nobody is physically
standing next to**, which is a materially different bar than "runs pip
install on a schedule."

The single most load-bearing guarantee in this system: **a bad release
can never permanently take a device offline.** A small, deliberately
never-upgraded supervisor process watches every restart and automatically
reverts to the last known-good version if a new release fails repeatedly
— before systemd's own crash-loop protection would otherwise give up and
leave the unit dead, unreachable except by physical/SSH access. Section 4
walks through this mechanism in full.

---

## 2. System architecture

### 2.1 The two machines involved

| | Developer machine | Raspberry Pi (fleet device) |
|---|---|---|
| Role | Builds, tests, and publishes releases | Runs the agent, self-updates, drives hardware |
| Key tool | `jetstan-cli`'s `jetstan_deploy.py` | systemd service `jetstan-agent` |
| Network | Talks to PyPI + the MQTT broker | Talks to PyPI + the MQTT broker |
| Trust level | Fully trusted (has PyPI credentials) | Untrusted by design (runs unprivileged, sandboxed) |

These two machines never talk to each other directly. All coordination
happens through two pieces of shared infrastructure that already exist
and are already trusted at internet scale:

- **PyPI** is the artifact store. Publishing a release *is* making it
  available to every device — there's no separate CDN or download server
  to operate, secure, or scale.
- **MQTT (HiveMQ Cloud)** is the trigger channel. A tiny JSON message
  tells a listening device "a new version exists" — the device does the
  actual fetching itself, from PyPI, over a connection it already
  authenticates.

### 2.2 High-level flow

```
┌─────────────────────┐         ┌──────────────┐         ┌─────────────────────────────┐
│  Developer machine   │         │              │         │   Raspberry Pi (per device)  │
│                      │         │   MQTT        │         │                              │
│ edit code/.ino       │         │   broker      │         │  systemd: jetstan-agent.service │
│      ↓               │         │  (HiveMQ)     │         │      ↓                       │
│ jetstan_deploy.py     │         │              │         │  supervisor.py (never upgraded) │
│  - test gate          │────────▶│  ota.available│────────▶│      ↓                       │
│  - build wheel        │ publish │   {version}   │ subscribe│  jetstan_agent (venv, upgradable)│
│  - upload to PyPI      │        │              │         │      ↓                       │
│  - publish MQTT trigger│        │              │         │  compile+flash Arduino (if changed)│
└─────────────────────┘         └──────────────┘         │      ↓                       │
                                                            │  connect to MQTT, steady state│
         PyPI (pypi.org) ◀───────────────────── pip install --no-deps --upgrade ───────────┘
```

### 2.3 Process architecture on one device

This is the part most easily glossed over and most important to get
right: **there are two independent install locations on every Pi, and
understanding why is the key to understanding the whole reliability
story.**

```
/opt/jetstan/
├── venv/                    ← REPLACED on every OTA update
│   └── lib/.../site-packages/jetstan_agent/   (pip install --upgrade touches only this)
└── supervisor.py            ← NEVER replaced by an OTA update
                                (written once by jetstan-agent-install; a plain
                                 sibling file, not inside venv/)

/etc/jetstan/
└── agent.env                ← operator-supplied config (MQTT creds, feature flags)

/var/lib/jetstan/            ← systemd StateDirectory, always writable by the service
├── update_state.json        ← rollback marker (this doc, §4.3)
├── arduino_firmware.version ← last-flashed firmware fingerprint
├── arduino_source.version   ← last-compiled sketch fingerprint
└── arduino-cli/             ← arduino-cli's own config/toolchain data
```

systemd's `ExecStart=` invokes `supervisor.py`, **not** the agent
directly. `supervisor.py` then launches the real agent
(`{venv}/bin/python -m jetstan_agent run`) as a *child* process. This
one indirection is what makes automatic rollback possible at all — see
§4.3 for exactly why.

### 2.4 The two Python packages in this repo

| Package | Ships to the Pi? | Purpose |
|---|---|---|
| `jetstan_agent/` | Yes (`pip install jetstan-agent`) | Generic, reusable OTA plumbing. Knows nothing about Arduino, motors, or any specific vehicle payload. |
| `software/` | Yes, bundled inside the same wheel | This project's *application* code — the Arduino firmware pipeline, and an extension point for custom MQTT commands. |

This split is deliberate and enforced throughout the codebase:
`jetstan_agent` never imports from `software`; it only ever asks, via a
try/`ImportError` guard, *"does `software` define something here?"* —
the same pattern used for both the deployment pipeline hook and custom
MQTT command handlers. The practical benefit: this OTA core could be
published as a general-purpose package and reused for a completely
different vehicle payload without touching a single line of
`jetstan_agent`.

A third, unpublished piece:

| Package | Ships to the Pi? | Purpose |
|---|---|---|
| `jetstan-cli`'s `jetstan_deploy.py` | No — dev-machine only | The release tool. Lives in the never-published `jetstan-cli` package - the root `pyproject.toml`'s `[tool.setuptools.packages.find]` (what actually builds the Pi-bound wheel) only ever pulls from `jetstan-agent/` and `software/`, so this is physically impossible to end up on a vehicle either way. |

---

## 3. Component reference

### 3.1 `jetstan_agent/` — the OTA core

| File | Responsibility |
|---|---|
| `config.py` | Single source of truth for every tunable value, all read from environment variables. Required values (`MQTT_HOST`/`_USERNAME`/`_PASSWORD`) have no default and raise `ConfigError` if missing. `client_id` defaults to a per-machine-derived value (`/etc/machine-id`), not a fixed string — see §6.4. |
| `mqtt.py` | TLS connection to the broker, subscribe, publish, auto-reconnect with backoff. Knows *nothing* about OTA semantics — it only ever hands `(topic, payload)` bytes to a callback. On first successful connect: signals systemd readiness (`sd_notify`) and clears the rollback marker (`updater.mark_update_healthy()`) — the same moment serves both purposes. |
| `message_router.py` | Parses each MQTT payload as JSON, dispatches by its `"type"` field. Invalid JSON or an unknown type is logged and swallowed, never raised — one bad message can never crash the agent. Merges in `software.handlers.CUSTOM_HANDLERS` automatically if present. |
| `updater.py` | The actual self-update logic: `pip install --no-deps --upgrade jetstan-agent==<version>` inside the venv, retried with backoff (propagation-lag tolerant), then a deliberate process exit so systemd relaunches into the new code. Also: writes the rollback marker after a successful upgrade, and exposes `mark_update_healthy()` to clear it. |
| `agent.py` | Composition root — owns the `MQTTClient`, wires incoming messages to `message_router`. |
| `cli.py` | The `jetstan-agent` console script. `run` is the foreground process (invoked by the *child* subprocess `supervisor.py` launches, not directly by systemd). `status`/`start`/`stop`/`restart`/`logs` operate on the systemd service itself via `service_cli.py`. |
| `installer.py` | `jetstan-agent-install` — the one-time, root-privileged setup: creates the unprivileged `jetstan` system account, a venv, writes the supervisor script, config directory, systemd unit; enables and starts the service. Every step is idempotent (checks existing state first) and rolls back everything it created if a later step fails. |
| `uninstaller.py` | `jetstan-agent-uninstall` — tiered removal (service only / +config / +everything). |
| `service_unit.py` | Renders the packaged systemd unit template with concrete values. |
| `service_cli.py` | Thin `systemctl`/`journalctl` wrappers — no logic of its own. |
| `system_checks.py` | Read-only root/systemd/distro checks used by the installer. |
| `sd_notify.py` | Minimal, stdlib-only `sd_notify(3)` client (readiness + watchdog pings) — no C-extension dependency. |
| `logger.py` | Configures the root logger once, at process startup. |
| `_atomic_write.py` | Shared write-then-rename helper — a crash mid-write can never leave a corrupt file behind. Used by both `installer.py` and `updater.py`. |
| `templates/agent.env.example` | The blank config template written on first install. |
| `templates/jetstan-agent.service.template` | The systemd unit, as a `.format()`-style template — see §6.1 for every hardening directive explained. |
| `templates/supervisor.py` | **The rollback supervisor.** Standalone, stdlib-only, copied verbatim to `/opt/jetstan/supervisor.py` at install time — a location no OTA update ever touches. Full mechanism in §4.3. |

### 3.2 `software/arduino_updates/` — the Arduino firmware pipeline

| File | Responsibility |
|---|---|
| `config.py` | `ArduinoConfig.from_env()` — every tunable for this subsystem, plus `BoardProfile` (board name → avrdude/arduino-cli parameters; `family` field is the extension point for future STM32/ESP32/RP2040 support). |
| `discovery.py` | Finds `/dev/ttyUSB*`/`/dev/ttyACM*` device nodes. On `auto`, refuses to guess between multiple candidates rather than risk flashing the wrong board. |
| `compiler.py` | Compiles the shipped sketch via `arduino-cli`. Skips compiling entirely if the source hasn't changed (SHA-256 fingerprint). Pins `arduino-cli`'s config file *and* its `$HOME`/`$XDG_*` environment explicitly — the unprivileged `jetstan` account has no home directory, and both mechanisms independently need somewhere writable (this was discovered and fixed as two separate real production bugs — see the module's own comments). |
| `firmware.py` | Content-fingerprints the compiled `.hex`; the fingerprint *is* the version — no manually-maintained version number to forget to bump. |
| `flasher.py` | Abstract `BoardFlasher` interface + `AVRDudeFlasher`. Retries with a paced delay between attempts (a failed write can leave an AVR bootloader needing a moment to recover, not just a resend). A future board family is "write a new `BoardFlasher` subclass, register it under a new `family` key" — nothing else changes. |
| `verifier.py` | Runs the board-specific verify step; a mismatch becomes a `VerificationError`, never a silent "probably fine." |
| `state_store.py` | The shared atomic-write/fingerprint-persistence primitive both `firmware.py` and `compiler.py` build on. |
| `exceptions.py` | One exception subclass per real failure mode (board missing, permission denied, timeout, compile failure, verification mismatch, unsupported board) — callers and logs are specific, never string-matching. |
| `__init__.py` | `check_and_flash()` (raises) / `sync_firmware_safe()` (never raises) — the public API. |
| `sample_firmware/motor_test/` | The validation sketch used throughout this project's own testing (currently: drive a motor driver's RPWM/LPWM pins at a fixed duty cycle from boot, nothing else). |

### 3.3 `software/deployment/` — the generic task pipeline

This package has **zero knowledge of Arduino, boards, or firmware.** It
is a small, real dependency-graph task runner:

| File | Responsibility |
|---|---|
| `dag.py` | `Task(name, run, depends_on, critical)` + `run_dag()`. Real topological ordering (Kahn's algorithm), cycle/unknown-dependency/duplicate-name detection *before* anything runs, per-task failure isolation (a `critical=True` task's failure marks everything downstream "skipped" rather than attempted; a bug in one task never crashes the runner itself). |
| `bootstrap.py` | `bootstrap_environment()` (installs/prepares pyserial, the Arduino core, and the state directory — the same runtime-installable set this project has always been willing to automate) and `validate_environment()` (checks-only: Python version, arduino-cli/avrdude/core presence, `dialout` group membership, state dir writability). Both are `critical=True` DAG tasks and the DAG's true root. |
| `pipeline.py` | This project's concrete graph: `bootstrap_environment` → `validate_environment` → `compile_arduino_firmware` → `verify_or_flash_arduino` → `start_serial_telemetry`. A future hardware target means registering more tasks *here* — `dag.py` never changes. |
| `__init__.py` | `run_deployment_dag()` — never raises, exactly mirroring `sync_firmware_safe`'s contract. |

`jetstan_agent/cli.py` calls this generically (`from software.deployment
import run_deployment_dag`, behind a try/`ImportError` guard) — it has no
idea the word "Arduino" exists anywhere in the system.

### 3.4 `software/` — everything else

| Path | Purpose |
|---|---|
| `handlers.py` | Extension point for custom MQTT commands, auto-merged into `message_router.py`. Ships one example (`example.ping`). |
| `gen_sample/`, `logic/`, `frontend/`, `test/server.py` | A self-contained demo: a simulated EV telemetry dashboard (FastAPI + a browser UI) used earlier in this project's life to validate the MQTT/OTA plumbing end-to-end. **Not part of the OTA or Arduino pipeline** — it's a separate, optional HTTP service you start by hand (`uvicorn software.test.server:app`), unrelated to `jetstan-agent.service`. Included here for completeness, not because a CTO review needs to trust it the same way.

### 3.5 `jetstan-cli`'s `jetstan_deploy.py` — the release tool

Runs on the developer's machine only. See §4.1 for its exact sequence.
Never runs unattended by design — it performs a real, public PyPI upload
and pushes a live update to every device on the topic, so it always
requires an explicit human confirmation unless `--yes` is passed
deliberately.

---

## 4. Technical use case — internal sequence flows

### 4.1 Publishing a release (developer machine)

```
1. Edit code (Python and/or the Arduino .ino source)
2. Bump [project].version in pyproject.toml
3. Run: python -m jetstan_cli.jetstan_deploy
   │
   ├─ read_version()               — from pyproject.toml
   ├─ version_already_published()  — hard-fail early if this exact version
   │                                  is already on PyPI (the single most
   │                                  common manual mistake this project's
   │                                  own history has hit)
   ├─ run_tests()                  — full pytest suite; a red suite blocks
   │                                  the release entirely
   ├─ clean_and_build()            — wipe dist/build/egg-info, rebuild from
   │                                  scratch (no stale-wheel re-upload risk)
   ├─ verify_dist_matches_version()— exactly one wheel, matching the
   │                                  expected version
   ├─ [confirmation prompt, unless --yes or --dry-run]
   ├─ twine_upload()               — real PyPI credentials, twine's own
   │                                  prompt/env-var resolution, untouched
   │                                  by this script
   ├─ wait_for_propagation()       — default 45s; PyPI's index needs a
   │                                  moment before every edge node serves
   │                                  the new version (a real, repeatedly-
   │                                  hit failure mode during this
   │                                  project's own testing)
   └─ publish_ota_message()        — {"type": "ota.available",
                                       "version": "<version>"} to the
                                      configured MQTT topic, via a
                                      *one-shot* connection with no
                                      explicit client_id (paho
                                      auto-generates one) — reusing the
                                      long-running agent's own client_id
                                      here would disconnect it the instant
                                      this publish connects (MQTT brokers
                                      drop the older connection when a new
                                      one claims the same client_id)
```

### 4.2 Normal update, on one device (happy path)

```
1. MQTTClient (mqtt.py) receives a message on the subscribed topic
2. _handle_message() hands (topic, payload) to message_router.route_message()
3. Payload parsed as JSON; "type": "ota.available" dispatches to
   _handle_ota_available(), which spawns a background thread (keeps the
   MQTT network loop — and its keepalive — unaffected by a multi-minute
   pip operation) running _apply_update_and_restart(version)
4. updater.apply_update(version):
   a. current_version() == requested version? → no-op, return False
      (idempotent against retained/duplicate MQTT deliveries)
   b. Retry loop (configurable attempts/delay):
      pip install --no-input --no-deps --upgrade jetstan-agent==<version>
      inside {venv}/bin/python
   c. On success: re-check current_version() (handles the "unpinned
      upgrade" case too, where the caller didn't specify an exact
      version) and write the rollback marker:
      {target_version, previous_version, attempts: 0,
       rollback_attempted: false}
      to /var/lib/jetstan/update_state.json (atomic write)
   d. Return True
5. updater.trigger_restart(): flush logging, os._exit(0)
6. systemd's Restart=always relaunches ExecStart= = supervisor.py
7. supervisor.py decide_and_run():
   - reads the marker just written
   - determines currently-installed version via a subprocess metadata
     lookup (works even if the newly-installed package is broken at
     import time — metadata lookup never imports the package's own code)
   - marker.target_version == installed version → this is a post-update
     boot; increment+persist attempts (=1), which is ≤ threshold (3)
   - launch_agent(): run {venv}/bin/python -m jetstan_agent run as a
     CHILD subprocess, environment inherited (so NOTIFY_SOCKET reaches
     it), block until it exits
8. The new agent process starts: cli.py _run() → loads MQTTConfig →
   runs the deployment pipeline (§4.4) → JetstanAgent.run() →
   MQTTClient.run_forever() → connects → _handle_connect():
   - client.subscribe(topic)
   - sd_notify.notify_ready()          [systemd now considers this boot
                                         successfully started]
   - updater.mark_update_healthy()     [deletes the marker - this
                                         version is no longer a rollback
                                         candidate, ever, even if it
                                         crashes hours later for an
                                         unrelated reason]
9. Steady state resumes.
```

### 4.3 Bad release, on one device (the mechanism that matters most)

```
Steps 1-7 identical to §4.2, except the newly-installed code fails
before step 8 ever reaches _handle_connect() — either a hard crash, an
import-time failure, or a watchdog timeout (Type=notify + WatchdogSec=60
already makes systemd treat a hang as equivalent to a crash for restart
purposes).

The child process exits (non-zero, or systemd kills it on watchdog
timeout) → supervisor.py's subprocess.run() returns → supervisor exits
with that code → systemd's Restart=always relaunches supervisor.py again.

This repeats. Each time, decide_and_run() reads the SAME marker,
increments "attempts" again (2, then 3), and launches the SAME broken
code again — because the marker's target_version still matches what's
installed, and the attempt count hasn't yet exceeded the threshold.

On the boot where attempts > 3 (the 4th invocation):
   - decide_and_run() does NOT launch the broken code again this time
   - marker.rollback_attempted is False → proceed with recovery:
   - attempt_downgrade(previous_version):
       {venv}/bin/python -m pip install --no-input --no-deps
       jetstan-agent==<previous_version>
   - On success: write a NEW marker —
       {target_version: previous_version, previous_version: previous_version,
        attempts: 0, rollback_attempted: true}
     and return exit code 1 (systemd relaunches the service)
   - systemd relaunches supervisor.py once more; this time
     marker.target_version == installed version (the just-restored
     previous_version) → attempts increments to 1 (≤ threshold) →
     launch_agent() runs the KNOWN-GOOD code
   - That code connects successfully → mark_update_healthy() clears
     the marker → steady state restored

Total device downtime: a handful of restart cycles (seconds to low tens
of seconds, bounded by RestartSec=5 x a small attempt count) — never an
indefinite outage requiring physical or SSH intervention.

Defense against infinite ping-pong: if the ROLLBACK target also fails
repeatedly (attempts exceeds threshold again with rollback_attempted
already True), the supervisor does NOT attempt a second rollback — there
is nothing further to fall back to with only one prior version tracked.
It logs a clear "giving up on automatic recovery" message and lets the
device settle into systemd's normal failed state once StartLimitBurst=8
is exhausted. This is a deliberate, honest failure mode: a human is
needed at that point regardless of how much retry logic exists, and the
system says so loudly rather than looping forever or claiming false
success.

Why 8, not 5: RestartSec=5 x an attempt threshold of 3 requires at least
~15-20s of restart budget before the supervisor's own logic ever gets to
act. StartLimitBurst was deliberately raised from its original default
of 5 (which could theoretically be exhausted by systemd's own
crash-loop protection in under the time the supervisor needs to
observe 3 attempts) to 8, with margin, so the supervisor's recovery
logic always gets to run before systemd's independent giveup mechanism
would otherwise short-circuit it.
```

### 4.4 Arduino firmware compile + flash

Runs as part of *every* agent startup — including every restart that
follows an OTA update — via `cli.py::_run()` calling
`software.deployment.run_deployment_dag()` before entering the MQTT
loop.

```
run_deployment_dag() → run_dag(build_pipeline())

Task 1: compile_arduino_firmware  (depends_on: nothing)
   ArduinoConfig.from_env()
   if not (enabled and auto_compile): no-op, task "succeeds" trivially
   else compile_sketch(config):
       - firmware_source directory must exist (else FirmwareNotFoundError)
       - fingerprint the source tree (SHA-256 over every file's
         relative path + contents, sorted for determinism)
       - if fingerprint matches the last-compiled one AND the output
         .hex still exists → log "unchanged", skip compiling entirely
       - else:
           - resolve arduino-cli on PATH (never installs it - raises a
             clear "run the one-time provisioning step" error if absent,
             deliberately: the OTA channel must never auto-install
             system packages - see §6.5)
           - run arduino-cli with an EXPLICIT --config-file, and with
             $HOME/$XDG_CACHE_HOME/$XDG_CONFIG_HOME all pinned to a
             directory the unprivileged jetstan account actually owns
             (two independent real bugs, both fixed this way - see
             compiler.py's own comments for the exact production
             errors that led here)
           - locate the exact expected <sketch-name>.ino.hex (never
             glob-and-guess if a build ever produces more than one file)
           - atomic-write it to firmware_path
           - persist the new source fingerprint

(Two tasks now run before Task 1: `bootstrap_environment` - installs
pyserial, provisions the Arduino core, creates the state dir - then
`validate_environment` - checks-only: Python version, arduino-cli/
avrdude/core presence, `dialout` group membership, state dir
writability. Both are critical=True; a failure in either blocks
compile/flash/telemetry entirely. See `bootstrap.py`.)

Task 2: verify_or_flash_arduino  (depends_on: compile_arduino_firmware)
   if compile_arduino_firmware failed (critical=True): this task is
   SKIPPED, not attempted - never flash from an unknown compile state
   else check_and_flash():
       if not enabled: no-op
       Firmware.load(firmware_path) - fingerprints the compiled .hex
       if fingerprint matches the last-flashed one → log "unchanged",
       skip flashing entirely
       else:
           resolve_port(configured_port) - explicit path, or auto-detect
           exactly one /dev/ttyUSB*|ttyACM* candidate (refuses to guess
           if zero or more than one exist)
           get_flasher(board_profile.family) → AVRDudeFlasher
           flash(): retries with a paced delay between attempts (not an
           instant tight loop - a failed write can leave the bootloader
           needing a moment to recover); permission-denied errors abort
           immediately rather than exhausting all retries pointlessly
           verify(): re-reads the board via avrdude in verify mode;
           mismatch → VerificationError, state NOT marked as flashed
           on full success: persist the new firmware fingerprint
```

### 4.4.1 Motor safety: bounded, explicit test protocol

The Raspberry Pi is not the real-time motor controller; the Arduino is.
The Pi can only ever ask the Arduino to run a bounded, explicitly-armed
test - never command the motor directly, and never as a side effect of
OTA install, firmware flashing, or agent startup.

**Firmware state machine** (`motor_test.ino`):

```
BOOT -> SAFE                  always, unconditionally - motor at 0%
SAFE -> ARMED                  on ARM
ARMED -> RUNNING               on a valid, in-bounds TEST command
RUNNING -> SAFE                 duration expiry, STOP, DISARM, invalid
                                 command, or host communication timeout
ARMED -> SAFE                   STOP, DISARM, or host communication timeout
```

`MAX_TEST_PERCENT` (95) and `MAX_TEST_DURATION_S` (5) are firmware
constants, enforced independently of anything the Pi sends - a
`TEST:99:5` is rejected outright, in firmware, even though the Pi-side
CLI would already have refused to send it. `HOST_TIMEOUT_MS` (3000ms)
forces `SAFE` if no host traffic arrives while `ARMED`/`RUNNING` - the
Pi crashing, the USB cable disconnecting, or `jetstan-agent` hanging
must never leave the motor spinning.

**Protocol** - newline-delimited ASCII, not JSON/binary (no
high-frequency real-time need that would justify either):

```
Host -> Arduino:  PING | STATUS | ARM | DISARM | TEST:<percent>:<seconds> | STOP
Arduino -> Host:  PONG:<firmware_version>:<board> | STATE:<SAFE|ARMED|RUNNING>:<percent> | TLM:{...}
```

**Linux side** - `serial_telemetry.py` remains the sole owner of the
serial connection (unchanged constraint); it sequences PING → ARM →
TEST → (heartbeat `STATUS` polls, also satisfying the firmware's own
watchdog) → SAFE entirely inside its existing read loop, driven by a
small `_TestSequence` state tracked locally, never a second connection
or thread. `jetstan-ev test-motor --target 10 --duration 5` (see
`software/cli.py`) only ever writes a request file
(`motor_test_request.json`, under `ArduinoConfig.state_dir`) and polls
for a result file (`motor_test_result.json`) - it never touches pyserial
itself.

```bash
jetstan-ev test-motor --target 10 --duration 5
```

**Migration path to a production MCU**: `motor_test.ino` is explicitly a
development/bring-up target. The protocol (`PING`/`ARM`/`TEST`/`STOP`/
`STATE`/`PONG`) and the Linux-side sequencing in `serial_telemetry.py`
are the actual interface contract; a production MCU that speaks the same
lines over the same USB-serial link is a drop-in replacement with zero
Linux-side changes. A future move to CAN or a different transport would
change only `serial_telemetry.py`'s connection layer - the request/
result IPC files, the CLI, and the state-machine semantics stay the same.

### 4.5 MQTT command routing (general case)

Every message on the subscribed topic goes through the same path:

```
mqtt.py: _handle_message(topic, payload)
  → agent.py: _handle_message(topic, payload)
    → message_router.route_message(payload):
        - json.loads(payload); invalid JSON → logged, swallowed, return
        - not a JSON object → logged, swallowed, return
        - look up command["type"] in _HANDLERS
        - unknown type → logged, swallowed, return
        - known type → call the handler

Built-in handlers: hello, restart, heartbeat, ota.available
Custom handlers: merged in from software.handlers.CUSTOM_HANDLERS at
import time, if that module exists - a single extra dict entry adds a
new command with zero changes to jetstan_agent itself.
```

---

## 5. Utility use case — how people actually use this

### 5.1 As a developer / maintainer

**Local development:**
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env      # fill in real or test MQTT credentials
python -m jetstan_agent    # run the agent in the foreground
pytest                     # run the full test suite (267 tests)
```

**Shipping a change** (Python code, or an Arduino sketch, or both):
```bash
# edit code
# bump version in pyproject.toml
python -m jetstan_cli.jetstan_deploy
```
One command. Test gate, build, publish, and OTA trigger all happen in
that one step, with an explicit confirmation before anything
irreversible (the PyPI upload, the fleet-wide push) actually happens.

### 5.2 As a fleet operator, standing up a new vehicle

```bash
# on a fresh Raspberry Pi OS install, over SSH:
sudo apt update && sudo apt install -y pipx
sudo pipx install --global jetstan-agent
sudo jetstan-agent-install \
  --mqtt-host <cluster>.hivemq.cloud \
  --mqtt-username <user> --mqtt-password '<pass>'
```
Three commands. The device is now running, connected, and will receive
every future OTA update automatically — no further manual steps, ever,
under normal operation.

**One-time, per-device, only if this vehicle has an Arduino attached:**
```bash
sudo apt install avrdude
curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh \
  | sudo BINDIR=/usr/local/bin sh
# + the arduino-cli config-file provisioning steps in INSTALL.md
```
This is the *only* thing that ever requires touching a device by hand
after initial setup — and it's deliberately, permanently manual (see
§6.5 for why that's a considered decision, not a gap).

**Day-to-day operational commands:**
```bash
sudo jetstan-agent status     # is it running?
sudo jetstan-agent logs -f    # live logs (journalctl under the hood)
sudo jetstan-agent restart    # manual restart, rarely needed
```

### 5.3 As an engineering due-diligence reviewer

What to actually go verify, in priority order:

1. **Does a bad release really recover itself?** — `INSTALL.md`'s
   "Reliability details" section documents the exact mechanism; §4.3 of
   this document walks through it step by step. The claim is falsifiable:
   publish a deliberately broken release and watch a device recover on
   its own within a bounded number of restart cycles.
2. **What can an attacker with MQTT credentials actually do?** — publish
   an `ota.available` message naming any PyPI version of this exact
   package. They cannot make the device run arbitrary code that isn't a
   published, `pip`-installable `jetstan-agent` release, and they cannot
   make it install new system packages (§6.5). Full threat model in §6.
3. **What happens if two devices are misconfigured identically?** — as
   of this release, they no longer can be by accident: `client_id`
   defaults to a per-machine-derived value, not a shared string (§6.4).
4. **Can a dependency update silently reach production?** — no:
   `--no-deps` + exact pins in `pyproject.toml` mean an OTA push only
   ever changes this package's own code (§6.3).

---

## 6. Security model & production hardening

### 6.1 systemd sandboxing, directive by directive

From `jetstan_agent/templates/jetstan-agent.service.template`:

| Directive | Effect |
|---|---|
| `User=jetstan` / `Group=jetstan` | Runs as a dedicated, unprivileged system account — never root. |
| `NoNewPrivileges=true` | The process (and anything it execs) can never gain privileges beyond what it starts with. |
| `ProtectSystem=strict` | The entire filesystem is read-only to this service except explicitly declared writable paths. |
| `ReadWritePaths={venv_dir}` | The one carve-out from the above — required for self-upgrade (`pip install` writes here) and for nothing else. |
| `StateDirectory=jetstan` / `CacheDirectory=jetstan` / `RuntimeDirectory=jetstan` | systemd-managed, automatically-writable directories under `/var/lib`, `/var/cache`, `/run` — used for the rollback marker, firmware state, and pip's cache, without weakening `ProtectSystem=strict` anywhere else. |
| `ProtectHome=yes` | Real user home directories are inaccessible (moot here — the service account has none). |
| `PrivateTmp=yes` | Isolated `/tmp` — build artifacts (Arduino compile output) never leak to or collide with anything else on the system. |
| `CapabilityBoundingSet=` / `AmbientCapabilities=` | Both empty — zero Linux capabilities available, at all. |
| `MemoryDenyWriteExecute=yes` / `RestrictRealtime=yes` / `LockPersonality=yes` / `SystemCallArchitectures=native` | Standard exploit-mitigation hardening — no writable+executable memory, no realtime scheduling abuse, no architecture confusion attacks. |
| `ProtectKernelTunables=yes` / `ProtectKernelModules=yes` / `ProtectControlGroups=yes` | No visibility into or ability to modify kernel tunables, modules, or cgroup configuration. |
| `SupplementaryGroups=dialout` + `PrivateDevices` left at its default | The one deliberate, documented exception: Arduino flashing needs real `/dev/ttyUSB*`/`ttyACM*` access. `PrivateDevices=yes` would hide those entirely, not just restrict them, so group membership is the access control instead. Dormant capability whenever `ARDUINO_ENABLED=false`. |
| `NotifyAccess=all` | Required because `ExecStart=` is `supervisor.py`, which runs the real agent as a *child* process — the default `main` would silently drop the child's readiness/watchdog signal. |

### 6.2 What an attacker with MQTT credentials *can* and *cannot* do

**Can:** publish `{"type": "ota.available", "version": "<any published
PyPI version of jetstan-agent>"}` and cause every subscribed device to
install that version.

**Cannot:**
- Install anything that isn't a real, published `jetstan-agent` release
  on PyPI (no arbitrary code execution path — the payload is a version
  string, not a script or binary).
- Cause a system package to be installed (§6.5 — that's a permanently
  manual, human-only action).
- Escalate to root — the process that receives and acts on the message
  runs fully unprivileged regardless of what version it becomes.
- Persist a compromise across a rollback — if the malicious "update" is
  actually just a legitimate-but-buggy release that crashes, §4.3's
  mechanism reverts it automatically. (A release that runs *successfully*
  but does something malicious is a different threat — see §9, package
  integrity is explicitly named as accepted risk.)

### 6.3 Dependency supply-chain control

`apply_update()`'s pip call always includes `--no-deps`, and every
runtime dependency in `pyproject.toml` is pinned to an exact version
(`==`, not a range). Together, these mean an OTA push **only ever
changes this package's own code** — never a transitive dependency,
silently, on a schedule outside this project's own release process.
Bumping a dependency is a deliberate, tested part of a normal release
(change the pin, `jetstan_deploy.py`'s test gate covers it) instead of
something that can change underneath a live fleet on its own timeline.

### 6.4 Per-device identity

`JETSTAN_MQTT_CLIENT_ID` defaults to a value derived from
`/etc/machine-id` (falling back to a MAC-address-derived value where
that file doesn't exist) — not a fixed string. Two devices sharing one
MQTT client ID is not a hypothetical: it is a documented, previously-hit
failure mode in this project's own testing (the broker disconnects
whichever connection is older the moment a second one claims the same
ID). This is now structurally prevented for any install that doesn't
explicitly override it.

### 6.5 Why system-level provisioning is permanently manual

This is a deliberate architectural boundary, not a missing feature: the
OTA/MQTT channel will **never** be extended to install new system
packages (`avrdude`, `arduino-cli`, or anything requiring `apt`/`sudo`).
Doing so would mean anyone who can publish a valid MQTT message gets
root-equivalent code execution on every device — directly defeating the
entire unprivileged-sandboxed-service design in §6.1. Every-push
automation (compile, flash) only ever uses tools that are *already
present*, installed once, by a human, over SSH. This tradeoff was
evaluated explicitly (not defaulted into) and is documented in both
`INSTALL.md` and `README.md`.

---

## 7. Configuration reference

All configuration is environment variables, loaded from
`/etc/jetstan/agent.env` in production (or a local `.env` file in
development, via `python-dotenv` — real environment variables always
take precedence, so this has zero effect in production).

### 7.1 Core agent (`jetstan_agent/config.py`)

| Variable | Required | Default |
|---|---|---|
| `MQTT_HOST` | Yes | — |
| `MQTT_USERNAME` | Yes | — |
| `MQTT_PASSWORD` | Yes | — |
| `MQTT_PORT` | No | `8883` |
| `MQTT_TOPIC` | No | `jetstan/demo/update` |
| `JETSTAN_MQTT_CLIENT_ID` | No | derived from `/etc/machine-id` (unique per device) |
| `JETSTAN_LOG_LEVEL` | No | `INFO` |
| `JETSTAN_UPDATE_MAX_ATTEMPTS` | No | `6` |
| `JETSTAN_UPDATE_RETRY_DELAY_SECONDS` | No | `20` |

### 7.2 Arduino pipeline (`software/arduino_updates/config.py`)

| Variable | Required | Default |
|---|---|---|
| `ARDUINO_ENABLED` | No | `false` |
| `ARDUINO_BOARD` | No | `uno` (also: `nano`, `mega2560`) |
| `ARDUINO_PORT` | No | `auto` |
| `ARDUINO_BAUD` | No | `115200` |
| `ARDUINO_AUTO_COMPILE` | No | `true` |
| `ARDUINO_FIRMWARE_SOURCE` | No | the packaged sample sketch |
| `ARDUINO_FIRMWARE_PATH` | No | `{ARDUINO_STATE_DIR}/firmware.hex` |
| `ARDUINO_CLI_PATH` | No | `arduino-cli` |
| `ARDUINO_CLI_CONFIG_FILE` | No | `{ARDUINO_STATE_DIR}/arduino-cli/arduino-cli.yaml` |
| `ARDUINO_COMPILE_TIMEOUT_SECONDS` | No | `60` |
| `ARDUINO_STATE_DIR` | No | `/var/lib/jetstan` |
| `ARDUINO_FLASH_RETRIES` | No | `3` |
| `ARDUINO_FLASH_RETRY_DELAY_SECONDS` | No | `3` |
| `ARDUINO_FLASH_TIMEOUT_SECONDS` | No | `60` |
| `ARDUINO_VERIFY_TIMEOUT_SECONDS` | No | `30` |
| `ARDUINO_AVRDUDE_PATH` | No | `avrdude` |

### 7.3 Installer flags (`jetstan-agent-install`)

| Flag | Effect |
|---|---|
| `--mqtt-host` / `--mqtt-username` / `--mqtt-password` | All-or-nothing; writes a fully working `agent.env` in one step instead of requiring a manual edit afterward. |
| `--mqtt-password-stdin` | Reads the password from stdin instead of argv — avoids shell-history/`ps` exposure. |
| `--mqtt-port` / `--mqtt-topic` | Optional overrides, defaults match §7.1. |

---

## 8. Testing strategy

**267 tests, zero real network/hardware/subprocess calls** — every
external interaction (`subprocess.run`, file I/O against real system
paths, MQTT, PyPI) is mocked via `pytest-mock`, following one consistent
convention throughout the codebase: redirect path constants under
`tmp_path`, patch OS-facing calls at the function boundary, assert on
both the mock's call arguments *and* real file contents where a test
touches `tmp_path` for real (proving the actual write happened, not just
that a function was called).

Notable test files, mapped to what they actually prove:

| Test file | Proves |
|---|---|
| `test_supervisor.py` | Every branch of the rollback decision tree — marker corruption fails open, attempts increment and persist before deciding, threshold triggers downgrade, a failed downgrade retries next boot, an already-failed rollback stops intervening rather than ping-ponging. |
| `test_updater.py` | Marker written only after a confirmed-successful upgrade (re-checking actual installed version, not trusting the request), `--no-deps` present on every upgrade call, configurable retry behavior. |
| `test_installer.py` | Full install idempotency, rollback-on-failure (LIFO unwind), credential-flag validation (including a newline-injection guard and a `--mqtt-host ''` edge case), the supervisor script actually gets written and `ExecStart=` actually points at it. |
| `test_deployment_dag.py` | The generic DAG engine in isolation — ordering, cycle detection, duplicate-name detection, critical-vs-non-critical failure propagation — with no Arduino-specific code anywhere in the test. |
| `test_arduino_compiler.py` | Source-fingerprint-based skip logic, exact (not globbed) output-file matching, the `$HOME`/`$XDG_*` environment pinning. |
| `test_jetstan_deploy.py` | The release tool's own safety checks — refuses to re-publish an already-live version, aborts before publishing on a test failure, never reaches the MQTT publish step if the PyPI upload itself failed. |
| `test_serial_telemetry.py` | The bounded motor-test sequence (PING→ARM→TEST→SAFE) through the real single-owner read loop — including timeout and unexpected-state rejection at every stage, and that a stale/already-seen request is never re-run. |
| `test_cli.py` | `jetstan-ev test-motor` never opens a serial connection itself — only writes a request file and polls a result file — and rejects out-of-bounds `--target`/`--duration` before ever writing anything. |

Run the full suite: `pytest -q` (or `python -m jetstan_cli.jetstan_deploy
--dry-run`, which runs it as part of the same gate a real release goes
through).

---

## 9. Known limitations & accepted risk

Named explicitly, not silently absent — each of these was a deliberate
scope decision, discussed and confirmed rather than defaulted into:

- **No cryptographic signing of the OTA payload or the PyPI package
  itself**, beyond what PyPI's own TLS + hash verification already
  provides. A compromised PyPI account (not an MQTT credential — see
  §6.2) could publish a legitimate-looking, unsigned malicious release.
- **No fleet-wide status/telemetry reporting.** Per-device health is
  visible via SSH + `journalctl` only; there is no central dashboard.
- **No canary or staged rollout.** Every device on the topic receives
  every push simultaneously — there is no mechanism to target a subset
  of the fleet or gate a release behind a smaller test cohort first.
- **No CI/CD pipeline.** Releases run from `jetstan-cli`'s `jetstan_deploy.py`
  on a developer's own machine; there is no GitHub Actions (or
  equivalent) enforcement that this is the *only* way a release reaches
  PyPI.
- **System-level tool provisioning is permanently manual** (§6.5) — by
  design, not oversight, but worth restating here as a real operational
  cost: every fleet device needs one human-run SSH session before its
  Arduino pipeline can function.
- **Single-hop rollback only.** The rollback mechanism (§4.3) tracks
  exactly one "previous known-good version," not a full history — it can
  recover from one bad release, not walk backward through several in
  sequence.

---

## 10. Repository layout reference

```
jetstan_agent/                 Core OTA agent (published to PyPI)
├── config.py                  All tunables, env-var loading
├── mqtt.py                    TLS connection, reconnect, watchdog
├── message_router.py          JSON command dispatch
├── updater.py                 Self-update + rollback-marker bookkeeping
├── agent.py                   Composition root
├── cli.py                     Console script entrypoint
├── installer.py               jetstan-agent-install
├── uninstaller.py             jetstan-agent-uninstall
├── service_unit.py            Renders the systemd unit
├── service_cli.py             systemctl/journalctl wrappers
├── system_checks.py           Read-only environment checks
├── sd_notify.py                Minimal systemd notify client
├── logger.py                   Root logger configuration
├── _atomic_write.py            Shared atomic-write helper
└── templates/
    ├── agent.env.example
    ├── jetstan-agent.service.template
    └── supervisor.py           Never-upgraded rollback supervisor

software/                      Application payload (published alongside jetstan_agent)
├── handlers.py                 Custom MQTT command extension point
├── arduino_updates/            Arduino firmware compile+flash pipeline
│   ├── config.py / discovery.py / compiler.py / firmware.py
│   ├── flasher.py / verifier.py / state_store.py / exceptions.py
│   └── sample_firmware/motor_test/motor_test.ino
├── deployment/                  Generic dependency-DAG task runner
│   ├── dag.py / pipeline.py / __init__.py
├── gen_sample/ logic/ frontend/ test/   Optional telemetry-dashboard demo
                                          (unrelated to the OTA/Arduino pipeline)

scripts/
└── jetstan_deploy.py           Dev-machine release tool (never ships)

tests/                          267 tests, one module per file above

jetstan-agent/INSTALL.md        Operational install/deploy guide
README.md                       Project overview + module-by-module rationale
TECHNICAL.md                    This document
```
