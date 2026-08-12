# Jetstan Agent

A production-grade OTA agent for Linux-based vehicles. It currently runs
on a Raspberry Pi, but the architecture is designed to move to
automotive Linux hardware without major changes.

It connects securely to HiveMQ Cloud, subscribes to the update topic,
routes incoming commands, and — for `ota.available` — upgrades itself
via `pip` and restarts. See **[INSTALL.md](jetstan-agent/INSTALL.md)** for running it
as a real systemd service (boot-start, crash/hang recovery, the OTA
update loop).

## Project layout

```
jetstan_agent/
    __init__.py      Package version.
    __main__.py      Enables `python -m jetstan_agent`.
    cli.py            argparse entrypoint (`jetstan-agent` console script).
    config.py         All tunable values and environment-variable loading.
    mqtt.py           TLS connection, subscribe, publish, auto-reconnect.
    agent.py          Wires MQTT to message routing; keeps the process alive.
    message_router.py Parses JSON commands and dispatches by "type".
    updater.py         Self-upgrade via pip + restart-to-apply; records the
                        rollback marker a bad release would need.
    _atomic_write.py    Shared write-then-rename helper (installer.py, updater.py).
    sd_notify.py       Minimal systemd readiness/watchdog notifications.
    logger.py          Central logging configuration.
    system_checks.py   Read-only root/systemd/distro checks for the installer.
    service_unit.py    Renders the packaged systemd unit template.
    service_cli.py     systemctl/journalctl wrappers.
    installer.py        `jetstan-agent-install` entrypoint.
    uninstaller.py      `jetstan-agent-uninstall` entrypoint.
    templates/          Packaged systemd unit, default agent.env, and
                        supervisor.py (see below - what ExecStart= actually
                        invokes, and why it isn't cli.py directly).
tests/
    (one test module per file above)
```

### Why each file exists

- **`config.py`** — the single source of truth for connection settings.
  Non-secret values (port, keepalive, topic) have defaults; the broker
  host, username, and password have none and must come from environment
  variables, so credentials never live in source control.
- **`mqtt.py`** — everything specific to talking to the broker (TLS
  handshake, subscribe, reconnect, systemd readiness/watchdog signaling).
  It knows nothing about OTA — it only hands raw `(topic, payload)` pairs
  to a callback.
- **`message_router.py`** — parses each payload as JSON and dispatches by
  `"type"`. Unknown types and invalid JSON are logged and swallowed, never
  raised — a single bad message can't crash the agent.
- **`updater.py`** — the actual OTA logic: `pip install --upgrade
  jetstan-agent==<version>` (with `--no-deps` and exact-pinned
  dependencies - an OTA push only ever touches this package's own code),
  then a deliberate process exit so systemd's `Restart=always` relaunches
  into the newly installed code. Also records what to fall back to if the
  new version turns out to be bad (`_write_pending_update_marker`) and
  clears that record once the new version proves itself alive
  (`mark_update_healthy`, called from `mqtt.py` on first successful
  connect) — see `templates/supervisor.py` for the other half of this.
- **`_atomic_write.py`** — the write-then-rename helper `installer.py`
  and `updater.py` both use, extracted once instead of duplicated (a
  crash mid-write can never leave a corrupt file behind).
- **`agent.py`** — the composition root. It owns the MQTT client and
  hands incoming payloads to `message_router`.
- **`logger.py`** — configures the root logger once, at startup.
- **`cli.py`** — `run` is the in-process foreground agent; `status`/
  `start`/`stop`/`restart`/`logs` are a separate concern — they operate
  on the *systemd service* itself via `service_cli.py`, so "start" never
  means two different things. Not what `ExecStart=` invokes directly —
  see `templates/supervisor.py`.
- **`templates/supervisor.py`** — a small, deliberately standalone file
  `installer.py` copies to `/opt/jetstan/supervisor.py`, a location
  `pip install --upgrade jetstan-agent` never touches. `ExecStart=`
  invokes *this*, which launches the real agent as a child process; if
  the same version fails 3 times running, it rolls back to the last
  version that proved itself healthy instead of retrying forever. Has to
  live outside the upgraded package: if it were a normal `jetstan_agent`
  submodule, a release that breaks at import time would take the
  recovery logic down with it. See [INSTALL.md](jetstan-agent/INSTALL.md#reliability-details)
  for the full mechanism.
- **`installer.py` / `uninstaller.py` / `service_unit.py` /
  `system_checks.py`** — turn `pip install jetstan-agent` into a managed,
  hardened systemd service. See [INSTALL.md](jetstan-agent/INSTALL.md) for the full
  flow and design rationale.
- **`__main__.py`** — enables `python -m jetstan_agent` (defaults to `run`).

## Configuration

All configuration is via environment variables (read by `config.py`).

| Variable                        | Required | Default                              |
|----------------------------------|----------|----------------------------------------|
| `MQTT_HOST`                      | Yes      | —                                        |
| `MQTT_USERNAME`                   | Yes      | —                                        |
| `MQTT_PASSWORD`                   | Yes      | —                                        |
| `MQTT_PORT`                       | No       | `8883`                                   |
| `MQTT_TOPIC`                      | No       | `jetstan/demo/update`                    |
| `JETSTAN_MQTT_CLIENT_ID`         | No       | derived from `/etc/machine-id` (unique per device - see below) |
| `JETSTAN_LOG_LEVEL`              | No       | `INFO`                                   |
| `JETSTAN_UPDATE_MAX_ATTEMPTS`    | No       | `6`                                       |
| `JETSTAN_UPDATE_RETRY_DELAY_SECONDS` | No   | `20`                                      |

`JETSTAN_MQTT_CLIENT_ID`'s default is per-machine-unique, not a fixed
string — two devices sharing one client ID is a real failure mode (the
broker disconnects whichever connection is older), not a hypothetical;
see [INSTALL.md](jetstan-agent/INSTALL.md#reliability-details). Only set this
explicitly if you need a specific, human-meaningful ID.

`JETSTAN_UPDATE_MAX_ATTEMPTS`/`_RETRY_DELAY_SECONDS` tune how hard the
agent retries a `pip install --upgrade` before giving up (e.g. while
PyPI's index is still propagating a fresh release) — the defaults were
tuned against home-network testing, not a moving vehicle's cellular
connectivity, so fleet deployments on cellular may want to widen this.

In production (systemd on the vehicle, CI, etc.) set these as real
environment variables — e.g. a systemd unit's `EnvironmentFile=` —
never hardcode them in a file that gets committed.

### Local development: `.env` file

For local development, `config.py` automatically loads
`jetstan-agent/.env` (via `python-dotenv`) before reading any
configuration — no manual `export` needed, and no code changes.

```bash
cp jetstan-agent/.env.example jetstan-agent/.env
# then edit jetstan-agent/.env and fill in MQTT_HOST / MQTT_USERNAME / MQTT_PASSWORD
```

`jetstan-agent/.env` is git-ignored, so credentials never get
committed. If a real environment variable is already set, it takes
precedence over `.env` — so this has no effect on production
deployments where `.env` won't even exist.

## Arduino firmware updates

`software/arduino_updates/` extends the OTA pipeline to also compile and
flash an Arduino connected to the Pi over USB — **fully automatically**,
as part of every agent restart (which includes right after every
self-update, since that ends in a restart). Once the one-time host setup
below is done, updating the Arduino side is just: edit the `.ino`, bump
the version, `python -m twine upload dist/*` — no SSH, no manual
`arduino-cli`/`avrdude` commands, ever again.

```
Agent update finishes -> Compile sketch (if source changed) -> Flash (if firmware changed) -> Verify -> Continue startup
```

This runs through `software/deployment/`, a small generic dependency-DAG
task runner (see below) — `jetstan_agent` itself has no idea this is
"Arduino," it just asks "does `software/` have a deployment pipeline to
run?", the same way it already asks whether `software/` has custom MQTT
commands. Today's pipeline is five tasks
(`bootstrap_environment` -> `validate_environment` ->
`compile_arduino_firmware` -> `verify_or_flash_arduino` ->
`start_serial_telemetry`); a future board (e.g. a custom PCB) means
registering more tasks in `software/deployment/pipeline.py`, not
touching the OTA plumbing again. `bootstrap_environment` and
`validate_environment` are both `critical=True`: a half-provisioned host
(missing Arduino core, no serial permissions, an unwritable state
directory, ...) is caught and stops the DAG before any firmware
compile/flash/telemetry ever runs — see `bootstrap.py`.

### Privileged installer vs. unprivileged runtime

This is the important split to understand — two layers, not one:

- **`jetstan-agent-install` (root, one-time, per Pi)**: creates the
  `jetstan` system account, grants it `dialout` group membership, sets
  up the systemd service — **and now also provisions `avrdude` and
  `arduino-cli`** (via `apt` and a pinned, checksum-verified download
  respectively — see `jetstan_agent/arduino_provision.py`, and
  [INSTALL.md](jetstan-agent/INSTALL.md#arduino-firmware-updates-optional)
  for exactly how). This is the *only* place anything in this project
  ever installs root-level system tooling — never the OTA-triggered
  runtime process, which has no path to root at all
  (`NoNewPrivileges=true`, empty `CapabilityBoundingSet=` in the systemd
  unit). Letting a remote MQTT message trigger `apt install`/system-tool
  installation would mean anyone who can publish to the topic gets
  root-equivalent code execution on the Pi — this boundary is what
  prevents that, and it is not weakened by automating provisioning: the
  automation moved into the same already-root, already-human-invoked
  installer run, not into the unprivileged runtime.
- **`bootstrap_environment`/`validate_environment` (unprivileged, every
  restart)**: with `avrdude`/`arduino-cli` already present (from the
  installer, or an earlier boot), the already-unprivileged agent
  reconciles what it *is* allowed to — its own pyserial dependency and
  the Arduino core — and then strictly validates the whole environment
  before compiling/flashing anything. No new privilege needed either
  way: only paths the systemd unit already grants write access to
  (`/var/lib/jetstan`, via `StateDirectory=`).

A fresh Pi only ever needs the one `sudo jetstan-agent-install` command
— no further manual dependency installation, no SSH round-trip to
`apt install`/`chmod`/`chown`/`usermod` anything, before or after.

### Configuration

Opt-in and off by default. Add to `/etc/jetstan/agent.env` (or the local
`software/.env` for development):

| Variable                             | Required | Default                                    |
|----------------------------------------|----------|-----------------------------------------------|
| `ARDUINO_ENABLED`                      | No       | `false`                                        |
| `ARDUINO_BOARD`                        | No       | `uno` (also: `nano`, `mega2560`)               |
| `ARDUINO_PORT`                         | No       | `auto` (or an explicit `/dev/tty...`)          |
| `ARDUINO_BAUD`                         | No       | `115200`                                       |
| `ARDUINO_AUTO_COMPILE`                 | No       | `true`                                         |
| `ARDUINO_FIRMWARE_SOURCE`              | No       | the packaged `sample_firmware/motor_test` sketch |
| `ARDUINO_FIRMWARE_PATH`                | No       | `{ARDUINO_STATE_DIR}/firmware.hex` (compiled output) |
| `ARDUINO_CLI_PATH`                     | No       | `arduino-cli`                                  |
| `ARDUINO_CLI_CONFIG_FILE`              | No       | `{ARDUINO_STATE_DIR}/arduino-cli/arduino-cli.yaml` |
| `ARDUINO_COMPILE_TIMEOUT_SECONDS`      | No       | `60`                                           |
| `ARDUINO_STATE_DIR`                    | No       | `/var/lib/jetstan`                             |
| `ARDUINO_FLASH_RETRIES`                | No       | `3`                                            |
| `ARDUINO_FLASH_RETRY_DELAY_SECONDS`    | No       | `3`                                            |
| `ARDUINO_FLASH_TIMEOUT_SECONDS`        | No       | `60`                                           |

Set `ARDUINO_AUTO_COMPILE=false` to fall back to the old workflow (manually
compile elsewhere and drop a `.hex` at `ARDUINO_FIRMWARE_PATH` yourself) —
useful if you'd rather not compile on-device, e.g. for a future board with
a different/heavier build system.

Both compiling and flashing skip themselves (with a clean log line, not
an error) when nothing changed: the sketch *source* is fingerprinted
(SHA-256 over its files) and compared against the last-compiled source
before invoking `arduino-cli` at all, and the compiled *`.hex`* output is
separately fingerprinted and compared against the last-flashed one before
invoking `avrdude` — so a routine Python-only OTA push doesn't re-compile
or re-flash anything, and an actual sketch change is always picked up,
with no manually-tracked version number to forget to bump.

### Module layout

`software/arduino_updates/` (Arduino/AVR-specific), matching the rest of
this repo's one-file-one-concern style:

- **`exceptions.py`** — one `ArduinoUpdateError` subclass per failure
  mode (board missing, permission denied, timeout, compile failure,
  verification mismatch, ...), so callers/logs are specific about what
  went wrong.
- **`config.py`** — `ArduinoConfig.from_env()`, plus the board-name ->
  avrdude/arduino-cli-parameters registry (`BoardProfile`).
- **`discovery.py`** — finds `/dev/ttyUSB*`/`/dev/ttyACM*` device nodes
  and resolves which one to use; refuses to guess if there's more than
  one and none is configured explicitly.
- **`compiler.py`** — compiles `ARDUINO_FIRMWARE_SOURCE` via `arduino-cli`
  (never installs it — raises a clear error if missing, pointing at the
  one-time setup step); skips compiling via a source fingerprint, same
  atomic-write state pattern as everything else here. Always passes
  `--config-file` explicitly rather than letting `arduino-cli` fall back
  to `$HOME/.arduino15` — the `jetstan` service account has no home
  directory, so that default resolution fails outright. See
  `ArduinoConfig`'s docstring and [INSTALL.md](jetstan-agent/INSTALL.md#arduino-firmware-updates-optional).
- **`firmware.py`** — content-fingerprints the compiled `.hex` and
  persists the last-flashed fingerprint (atomic write, same pattern as
  `installer.py`).
- **`flasher.py`** — an abstract `BoardFlasher` interface plus
  `AVRDudeFlasher`. Adding STM32/ESP32/RP2040 support later means
  adding another `BoardFlasher` subclass and a `FLASHERS` entry —
  nothing in the OTA pipeline changes.
- **`verifier.py`** — runs the board-specific verify step and turns a
  mismatch into a `VerificationError`.
- **`__init__.py`** — `check_and_flash()` (raises on failure) and
  `sync_firmware_safe()` (never raises).
- **`sample_firmware/motor_test/`** — a minimal sketch implementing a
  `SAFE -> ARMED -> RUNNING` safety state machine: the motor is at 0% in
  every state except `RUNNING`, which only a bounded, explicit
  `TEST:<percent>:<seconds>` command received while `ARMED` can ever
  reach (see "Motor safety, testing, and telemetry validity" below).
  Booting, being flashed, or being armed alone never spins the motor.

`software/deployment/` (generic — knows nothing about Arduino):

- **`dag.py`** — `Task(name, run, depends_on, critical)` plus `run_dag()`:
  real topological ordering (Kahn's algorithm), cycle/unknown-dependency
  detection before anything runs, per-task failure isolation (a
  `critical=True` task's failure skips everything downstream of it; a
  bug in one task never crashes the runner).
- **`bootstrap.py`** — `bootstrap_environment()` (installs/prepares what
  this unprivileged process is actually allowed to: pyserial, the
  Arduino core, the state directory) and `validate_environment()`
  (checks-only: Python version, arduino-cli/avrdude/core, `dialout`
  group membership, state dir writability) — the DAG's true root.
- **`pipeline.py`** — this project's concrete graph:
  `bootstrap_environment` -> `validate_environment` ->
  `compile_arduino_firmware` -> `verify_or_flash_arduino` ->
  `start_serial_telemetry`. A future board gets its own tasks registered
  here.
- **`__init__.py`** — `run_deployment_dag()`, never raises — what
  `jetstan_agent/cli.py` actually calls before starting the MQTT loop.

### Motor safety, testing, and telemetry validity

**Safety state machine** (`motor_test.ino`): `BOOT -> SAFE` always,
unconditionally. `SAFE -> ARMED` on `ARM`. `ARMED -> RUNNING` only on a
valid, in-bounds `TEST:<percent>:<seconds>`. Any of duration expiry,
`STOP`, `DISARM`, or a host-communication timeout forces back to `SAFE`.
Nothing in this codebase — no DAG task, no MQTT/OTA handler, no
bootstrap/validation step — ever sends `ARM` or `TEST` automatically;
the only origin is a human running `jetstan-ev test-motor` (below).

**Running the bounded test**:

```bash
jetstan-ev test-motor --target 10 --duration 5
```

This only ever writes a request file — `serial_telemetry.py` (the sole
owner of the serial connection) is what actually sequences
`PING -> ARM -> TEST -> SAFE` and reports the result. Expect log lines
shaped like:

```
Motor test requested: 10% for 5s (request_id=...)
Request accepted - querying Arduino identity.
Arduino identity: firmware=0.1.0 board=uno
Sending ARM
Arduino state: ARMED
Sending TEST:10:5
Arduino state: RUNNING
Arduino state: SAFE
Motor test completed: PASS (10% for 5s).
```

A failure reports a specific, fixed `reason_code` (not just "FAIL") so
you can tell *where* it broke: `ARDUINO_NOT_RESPONDING` (no `PONG` —
check the USB connection/port), `ARM_TIMEOUT`/`TEST_TIMEOUT` (Arduino
went quiet mid-sequence), `TEST_REJECTED`/`UNEXPECTED_STATE` (Arduino
reported a different state than expected — check firmware version and
`MAX_TEST_PERCENT`/`MAX_TEST_DURATION_S`), `STOP_CONFIRM_TIMEOUT`
(never reported back to `SAFE`). If it reaches `RUNNING` in the logs but
the shaft doesn't turn, the problem is below this software's state
machine entirely — PWM output, motor driver, or the motor/power wiring.

**A persisted request is never itself authorization**: `motor_test_request.json`
is discarded unconditionally the moment `serial_telemetry.py`'s
connection (re)opens — covering a full reboot, an OTA-triggered restart,
or even a mid-operation serial reconnect — before it's ever inspected,
plus a defense-in-depth 30-second age check for anything that somehow
arrives mid-session already stale. A command from a previous session can
never unexpectedly start the motor.

**Telemetry validity** — `latest_telemetry.json` now includes
`pack_temp_valid`: `true` once the DS18B20 has produced at least one
CRC-validated reading since the Arduino's last boot, `false` if
`pack_temp_c` is still `readPackTempC()`'s untouched startup default
(`25.0`) and not a real measurement, `null`/absent for an older firmware
build that predates this field. `pack_voltage_v` carries **no** such
flag — this firmware build has no hardware signal (e.g. a
sensor-presence line) to distinguish a genuine near-zero reading from a
disconnected sensor, so a raw `0.0` there is inherently ambiguous; don't
treat it as a confirmed physical measurement without independent
verification (a multimeter). Telemetry parsing and the ARM/TEST state
machine are fully separate code paths in `serial_telemetry.py`'s read
loop — a `TLM:` line, valid or not, is never seen by the sequencing logic
and can never itself gate or trigger a motor state transition.

## Install locally (editable)

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Run

Either export the variables directly:

```bash
export MQTT_HOST="xxxxxxxx.s1.eu.hivemq.cloud"
export MQTT_USERNAME="your-username"
export MQTT_PASSWORD="your-password"
```

or, for local development, create a `.env` file as shown above and skip
the `export` lines entirely. Then:

```bash
python -m jetstan_agent
# or, equivalently:
jetstan-agent run
```

On startup the agent connects over TLS, subscribes to
`jetstan/demo/update`, and logs every message it receives. If the
connection drops (or the broker is briefly unreachable), it reconnects
automatically with backoff — no restart needed.

## Test connectivity

1. Run the agent as shown above and leave it running.
2. From the [HiveMQ Cloud console](https://console.hivemq.cloud) (or
   any MQTT client, e.g. `mosquitto_pub`), publish a message to
   `jetstan/demo/update`:

   ```bash
   mosquitto_pub -h <your-cluster-host> -p 8883 --cafile /etc/ssl/certs/ca-certificates.crt \
     -u <username> -P <password> -t jetstan/demo/update -m '{"version": "1.0.1"}'
   ```

3. Confirm the agent's log output prints the received message.

## Run the test suite

```bash
pytest
```
