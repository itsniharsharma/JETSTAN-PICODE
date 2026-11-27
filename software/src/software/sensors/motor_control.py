"""Cross-process hand-off for motor speed commands: dashboard -> Arduino.

The FastAPI dashboard (``software/test/server.py``) and the process that
actually owns the Arduino's serial connection (``jetstan_agent``, via
``software/sensors/serial_telemetry.py``) are two different OS
processes - the same constraint ``telemetry_store.py`` documents, just
running in the opposite direction. A browser's speed-slider request
writes a small JSON file here; ``serial_telemetry.py``'s already-running
read loop picks it up and forwards it to the Arduino as a ``CMD:`` line
on the same open connection - one thread keeps sole ownership of the
serial port, so there's never a risk of two processes fighting over the
same file descriptor.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from software.arduino_updates.state_store import atomic_write

logger = logging.getLogger(__name__)

COMMAND_FILENAME = "motor_command.json"
MIN_SPEED_PERCENT = 0
MAX_SPEED_PERCENT = 100


@dataclass(frozen=True)
class MotorCommand:
    timestamp: float
    speed_percent: int


def write_speed_command(state_dir: Path, speed_percent: int) -> MotorCommand:
    """Record a new desired motor speed, for serial_telemetry.py to forward.

    Raises :class:`ValueError` if ``speed_percent`` is out of range -
    the dashboard endpoint turns that into a 4xx response rather than
    silently clamping a value the operator didn't actually ask for.
    """
    if not (MIN_SPEED_PERCENT <= speed_percent <= MAX_SPEED_PERCENT):
        raise ValueError(
            f"speed_percent must be between {MIN_SPEED_PERCENT} and "
            f"{MAX_SPEED_PERCENT}, got {speed_percent}."
        )
    command = MotorCommand(timestamp=time.time(), speed_percent=speed_percent)
    atomic_write(
        state_dir / COMMAND_FILENAME,
        json.dumps({"timestamp": command.timestamp, "speed_percent": command.speed_percent}),
    )
    return command


def clear_pending_command(state_dir: Path) -> None:
    """Remove any pending motor-speed command.

    Called after a genuine firmware flash (see
    ``software/deployment/pipeline.py``'s ``_flash_arduino_task``): a real
    flash resets the Arduino's RAM back to the freshly-compiled firmware's
    own boot-default speed, so a command written before that flash (an
    earlier dashboard session, a manual test) must not be replayed by
    ``serial_telemetry.py``'s next connection onto the new firmware -
    silently overriding its intended default within seconds of it taking
    effect. A no-op if nothing was ever written - same "safe to call
    unconditionally" contract every other state-file helper in this
    project follows.
    """
    (state_dir / COMMAND_FILENAME).unlink(missing_ok=True)


def read_pending_command(state_dir: Path) -> Optional[MotorCommand]:
    """Return the last-written command, or ``None`` if there isn't one yet."""
    path = state_dir / COMMAND_FILENAME
    try:
        payload = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    try:
        return MotorCommand(
            timestamp=float(payload["timestamp"]),
            speed_percent=int(payload["speed_percent"]),
        )
    except (KeyError, TypeError, ValueError):
        logger.warning("Malformed motor command file at %s, ignoring.", path)
        return None


# ---- Bounded motor test IPC: `jetstan-ev test-motor` -> serial_telemetry.py ----
#
# A separate request/result pair from MotorCommand above, deliberately:
# the old speed command is a fire-and-forget "set the duty cycle", one-way,
# no response. A test request needs a *sequenced* exchange (ARM, then TEST,
# then watch for SAFE - see serial_telemetry.py) and a result the CLI can
# poll for, neither of which the old mechanism has any notion of. Both
# still flow through the same single serial-owning thread, via the same
# atomic-write state-file pattern - no new serial connection, no new
# ownership.
#
# These bounds are convenience validation for a human typing a CLI
# command - motor_test.ino enforces the same limits independently, in
# firmware, and is the actual safety boundary. This exists only to fail
# a typo fast and clearly, before it ever reaches the serial link.

TEST_REQUEST_FILENAME = "motor_test_request.json"
TEST_RESULT_FILENAME = "motor_test_result.json"
MIN_TEST_TARGET_PERCENT = 1
MAX_TEST_TARGET_PERCENT = 95
MIN_TEST_DURATION_SECONDS = 1
MAX_TEST_DURATION_SECONDS = 5

# Continuous run (`jetstan-ev run-motor`, the dashboard slider) - same
# request slot and the same boot-invalidation/age protections as the
# bounded test, but the motor keeps running until a stop, or until the
# host stops heartbeating (motor_test.ino's HOST_TIMEOUT_MS watchdog). MAX
# matches motor_test.ino's own MAX_RUN_PERCENT, the real safety boundary.
DEFAULT_RUN_PERCENT = 70
MIN_RUN_PERCENT = 1
MAX_RUN_PERCENT = 100

# The motor's speed at 100% duty - what the dashboard gauge's full circle
# represents. Per motor, so configurable (MOTOR_MAX_RPM); PWM duty is not
# measured RPM (there is no encoder), so rpm shown = percent x this.
DEFAULT_MAX_RPM = 3350
_ENV_MAX_RPM = "MOTOR_MAX_RPM"

# Last motor state the Arduino itself reported (STATE:<name>:<percent>),
# published by serial_telemetry.py for the dashboard to read - the
# confirmed state, not merely what was last requested.
MOTOR_STATE_FILENAME = "motor_state.json"

MODE_TEST = "test"
MODE_RUN = "run"
MODE_STOP = "stop"

# Opt-in, per device (/etc/jetstan/agent.env): when set, jetstan-agent's
# serial link runs the motor continuously at this percent as soon as it
# connects - i.e. after every deploy, agent restart, or reboot - and
# restarts it if it drops to SAFE. Unset keeps activation human-invoked.
_ENV_AUTO_RUN_PERCENT = "MOTOR_AUTO_RUN_PERCENT"


def max_rpm_from_env() -> int:
    """MOTOR_MAX_RPM, or DEFAULT_MAX_RPM if unset/invalid."""
    raw = os.environ.get(_ENV_MAX_RPM, "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_RPM
    except ValueError:
        logger.error("%s=%r is not a whole number; using %d.", _ENV_MAX_RPM, raw, DEFAULT_MAX_RPM)
        return DEFAULT_MAX_RPM
    return value if value > 0 else DEFAULT_MAX_RPM


def write_motor_state(state_dir: Path, state: str, percent: int) -> None:
    """Record a STATE line the Arduino just reported. Best-effort: a
    failed write only means the dashboard shows the previous state a
    little longer."""
    try:
        atomic_write(
            state_dir / MOTOR_STATE_FILENAME,
            json.dumps({"state": state, "percent": percent, "timestamp": time.time()}),
        )
    except OSError:
        logger.debug("Could not write %s.", MOTOR_STATE_FILENAME, exc_info=True)


def read_motor_state(state_dir: Path) -> Optional[dict]:
    """The last state the Arduino reported, or ``None`` if none yet."""
    try:
        payload = json.loads((state_dir / MOTOR_STATE_FILENAME).read_text())
        return {
            "state": str(payload["state"]),
            "percent": int(payload["percent"]),
            "timestamp": float(payload["timestamp"]),
        }
    except (FileNotFoundError, json.JSONDecodeError, OSError, KeyError, TypeError, ValueError):
        return None


def auto_run_percent_from_env() -> Optional[int]:
    """MOTOR_AUTO_RUN_PERCENT as a validated percent, or ``None`` if it's
    unset. An invalid or out-of-range value is logged and treated as
    unset - never clamped into a speed nobody configured."""
    raw = os.environ.get(_ENV_AUTO_RUN_PERCENT, "").strip()
    if not raw:
        return None
    try:
        percent = int(raw)
    except ValueError:
        logger.error("%s=%r is not a whole number; motor auto-run disabled.", _ENV_AUTO_RUN_PERCENT, raw)
        return None
    if not (MIN_RUN_PERCENT <= percent <= MAX_RUN_PERCENT):
        logger.error(
            "%s=%d is outside %d-%d; motor auto-run disabled.",
            _ENV_AUTO_RUN_PERCENT, percent, MIN_RUN_PERCENT, MAX_RUN_PERCENT,
        )
        return None
    return percent


@dataclass(frozen=True)
class MotorTestRequest:
    timestamp: float
    target_percent: int
    duration_seconds: int
    # Exact identity for this one request, independent of timestamp
    # precision/serialization - what a result is actually correlated
    # against (see write_test_result/cli.py). Optional only for
    # backward-compatible parsing of a request file written by an older
    # build during a mid-upgrade window; write_test_request always sets
    # a real one.
    request_id: Optional[str] = None
    # MODE_TEST (bounded TEST:<pct>:<s>), MODE_RUN (continuous RUN:<pct>)
    # or MODE_STOP. A request file from an older build has no mode and is
    # a bounded test.
    mode: str = MODE_TEST


def write_test_request(
    state_dir: Path, target_percent: int, duration_seconds: int
) -> MotorTestRequest:
    """Record a request to run the bounded, explicit motor test.

    Raises :class:`ValueError` outside the allowed range - same
    fail-fast-on-a-typo reasoning as :func:`write_speed_command`.
    """
    if not (MIN_TEST_TARGET_PERCENT <= target_percent <= MAX_TEST_TARGET_PERCENT):
        raise ValueError(
            f"target_percent must be between {MIN_TEST_TARGET_PERCENT} and "
            f"{MAX_TEST_TARGET_PERCENT}, got {target_percent}."
        )
    if not (MIN_TEST_DURATION_SECONDS <= duration_seconds <= MAX_TEST_DURATION_SECONDS):
        raise ValueError(
            f"duration_seconds must be between {MIN_TEST_DURATION_SECONDS} and "
            f"{MAX_TEST_DURATION_SECONDS}, got {duration_seconds}."
        )
    return _write_request(state_dir, MODE_TEST, target_percent, duration_seconds)


def write_run_request(state_dir: Path, target_percent: int = DEFAULT_RUN_PERCENT) -> MotorTestRequest:
    """Request a continuous run at ``target_percent`` (PWM duty cycle).

    Raises :class:`ValueError` outside the allowed range - same
    fail-fast-on-a-typo reasoning as :func:`write_test_request`.
    """
    if not (MIN_RUN_PERCENT <= target_percent <= MAX_RUN_PERCENT):
        raise ValueError(
            f"target_percent must be between {MIN_RUN_PERCENT} and "
            f"{MAX_RUN_PERCENT}, got {target_percent}."
        )
    return _write_request(state_dir, MODE_RUN, target_percent, 0)


def write_stop_request(state_dir: Path) -> MotorTestRequest:
    """Request the motor be stopped (STOP -> SAFE), whatever it's doing."""
    return _write_request(state_dir, MODE_STOP, 0, 0)


def _write_request(
    state_dir: Path, mode: str, target_percent: int, duration_seconds: int
) -> MotorTestRequest:
    request = MotorTestRequest(
        timestamp=time.time(),
        target_percent=target_percent,
        duration_seconds=duration_seconds,
        request_id=uuid.uuid4().hex,
        mode=mode,
    )
    atomic_write(
        state_dir / TEST_REQUEST_FILENAME,
        json.dumps(
            {
                "timestamp": request.timestamp,
                "target_percent": request.target_percent,
                "duration_seconds": request.duration_seconds,
                "request_id": request.request_id,
                "mode": request.mode,
            }
        ),
    )
    return request


def clear_pending_test_request(state_dir: Path) -> None:
    """Remove a pending motor test request without acting on it.

    Called when a request is found too stale to honor (see
    ``serial_telemetry.py``'s ``_MAX_TEST_REQUEST_AGE_SECONDS``) - a
    no-op if nothing was ever written, same "safe to call
    unconditionally" contract as :func:`clear_pending_command`.
    """
    (state_dir / TEST_REQUEST_FILENAME).unlink(missing_ok=True)


def read_pending_test_request(state_dir: Path) -> Optional[MotorTestRequest]:
    """Return the last-written test request, or ``None`` if there isn't one."""
    path = state_dir / TEST_REQUEST_FILENAME
    try:
        payload = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    try:
        mode = payload.get("mode", MODE_TEST)
        if mode not in (MODE_TEST, MODE_RUN, MODE_STOP):
            raise ValueError(f"unknown mode {mode!r}")
        return MotorTestRequest(
            timestamp=float(payload["timestamp"]),
            target_percent=int(payload["target_percent"]),
            duration_seconds=int(payload["duration_seconds"]),
            request_id=payload.get("request_id"),
            mode=mode,
        )
    except (KeyError, TypeError, ValueError):
        logger.warning("Malformed motor test request file at %s, ignoring.", path)
        return None


def write_test_result(
    state_dir: Path,
    *,
    request_timestamp: float,
    passed: bool,
    final_state: str,
    detail: str,
    firmware_version: Optional[str] = None,
    board: Optional[str] = None,
    request_id: Optional[str] = None,
    reason_code: Optional[str] = None,
) -> None:
    """Record the outcome of a completed (or failed/timed-out) test sequence.

    ``firmware_version``/``board`` are only ever populated if the PONG
    stage completed (see serial_telemetry.py's ``_TestSequence``) - a
    request that fails before then (e.g. Arduino never responds) simply
    reports neither, honestly, rather than a stale or guessed identity.

    ``reason_code`` is only ever set on a failure - a short, fixed,
    machine-checkable label (e.g. ``ARM_TIMEOUT``, ``TEST_REJECTED``; see
    serial_telemetry.py's ``_classify_failure_reason``) so a caller (the
    CLI, a future dashboard) can branch on *why* without parsing
    ``detail``'s free-text sentence.
    """
    atomic_write(
        state_dir / TEST_RESULT_FILENAME,
        json.dumps(
            {
                "request_timestamp": request_timestamp,
                "request_id": request_id,
                "passed": passed,
                "final_state": final_state,
                "detail": detail,
                "reason_code": reason_code,
                "firmware_version": firmware_version,
                "board": board,
                "completed_at": time.time(),
            }
        ),
    )


def read_test_result(state_dir: Path) -> Optional[dict]:
    """Return the last-written test result, or ``None`` if none exists yet."""
    path = state_dir / TEST_RESULT_FILENAME
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
