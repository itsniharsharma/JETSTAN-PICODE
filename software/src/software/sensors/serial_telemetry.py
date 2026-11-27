"""Reads live voltage/temperature telemetry from the Arduino over USB
serial and publishes it to the shared state file
``software.sensors.telemetry_store`` reads back - and, in the other
direction, forwards pending motor speed commands
(``software.sensors.motor_control``) from the dashboard to the Arduino,
and sequences the bounded, explicit motor test (``jetstan-ev
test-motor``) through ARM -> TEST -> SAFE - all on the same connection.

Started by ``software/deployment/pipeline.py``'s ``start_serial_telemetry``
task, only after ``verify_or_flash_arduino`` has completed - avrdude needs
exclusive access to the port while flashing, so this must never hold it
open before that's done.

One thread owns the connection for both directions deliberately: pyserial
isn't guaranteed safe for concurrent access from multiple threads, and a
single owner also means there's exactly one place that can ever write to
the Arduino, never two racing to send different commands. The motor-test
sequence below is driven from inside this same loop for exactly that
reason - it never opens a second connection.

Deliberately never raises out of the background thread it starts: a
disconnected sensor, a bad line, or a missing ``pyserial`` install must
degrade to "no real reading available" (the dashboard falls back to
simulated values - see ``software/test/server.py``), never take the
agent down.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from software.arduino_updates.state_store import atomic_write
from software.infrastructure.hardware.serial_port import SerialPort, open_real_serial_port
from software.sensors.motor_control import (
    MODE_RUN,
    MODE_STOP,
    MotorTestRequest,
    clear_pending_test_request,
    read_pending_command,
    read_pending_test_request,
    write_motor_state,
    write_test_result,
)

logger = logging.getLogger(__name__)

TELEMETRY_FILENAME = "latest_telemetry.json"
_TELEMETRY_PREFIX = "TLM:"
_STATE_PREFIX = "STATE:"
_PONG_PREFIX = "PONG:"
_COMMAND_PREFIX = "CMD:"
_RECONNECT_DELAY_SECONDS = 5.0
_READ_TIMEOUT_SECONDS = 2.0

# A motor test request is only ever meant to be consumed within one CLI
# invocation's own wait window (cli.py's _CLI_TIMEOUT_SECONDS, 20s) - if
# it's still sitting on disk any later than that, the CLI that wrote it
# has already given up and reported FAIL on its own. Without this bound,
# a request file surviving a reboot (this thread's own
# last_seen_test_request_at always resets to 0.0 on every fresh start -
# see _read_and_publish_forever) would otherwise be replayed as if it
# were freshly issued, silently arming and spinning the motor on boot.
# Set comfortably above the CLI's own timeout, never below it - a
# command existing on disk is never, by itself, authorization to act on
# it; see motor_control.py's module docstring.
_MAX_TEST_REQUEST_AGE_SECONDS = 30.0

# Motor-test sequencing timeouts. Generous relative to a single USB-serial
# round trip, but each one bounds how long the CLI can be left waiting
# for a stage that's never going to arrive (Arduino unplugged mid-test,
# firmware rejected the request, etc.) - see _tick_test_sequence.
_PONG_TIMEOUT_SECONDS = 2.0
_ARM_CONFIRM_TIMEOUT_SECONDS = 2.0
_TEST_CONFIRM_TIMEOUT_SECONDS = 2.0
_STOP_CONFIRM_MARGIN_SECONDS = 3.0  # added on top of the requested duration
# Sent periodically while a sequence is outstanding, both to make
# progress (poll for STATE) and to keep motor_test.ino's own
# HOST_TIMEOUT_MS watchdog satisfied - see that file's header comment on
# why this must stay comfortably below it.
_HEARTBEAT_INTERVAL_SECONDS = 1.0

# A continuous run (MODE_RUN) sits in this stage, with no deadline, for as
# long as the motor runs: the loop keeps heartbeating STATUS (which is what
# keeps motor_test.ino's watchdog from stopping it) and only a stop request
# may preempt it.
_STAGE_RUNNING = "running"

# Auto-run (MOTOR_AUTO_RUN_PERCENT): the first attempt waits a moment after
# the port opens - opening it resets an Uno, and its bootloader swallows
# anything sent in the first ~2s - then any failed or ended run is retried
# at this interval (unless an operator stopped it).
_AUTO_RUN_INITIAL_DELAY_SECONDS = 3.0
_AUTO_RUN_RETRY_SECONDS = 10.0


@dataclass
class _TestSequence:
    """In-progress motor sequence (bounded test, continuous run, or stop)
    - local to one connection's read loop, never touches the serial port
    from anywhere else."""

    request: MotorTestRequest
    # test: "awaiting_pong" -> "awaiting_armed" -> "awaiting_running" -> "awaiting_stopped"
    # run:  "awaiting_pong" -> "awaiting_armed" -> "awaiting_running" -> "running"
    # stop: "awaiting_stopped"
    stage: str
    deadline: float
    last_heartbeat: float = 0.0
    firmware_version: str | None = None
    board: str | None = None


# Fixed, machine-checkable labels for why a test sequence failed - see
# _classify_failure_reason. A caller (the CLI, a future dashboard) can
# branch on these without parsing detail's free-text sentence.
FAILURE_ARDUINO_NOT_RESPONDING = "ARDUINO_NOT_RESPONDING"
FAILURE_ARM_TIMEOUT = "ARM_TIMEOUT"
FAILURE_TEST_TIMEOUT = "TEST_TIMEOUT"
FAILURE_TEST_REJECTED = "TEST_REJECTED"
FAILURE_STOP_CONFIRM_TIMEOUT = "STOP_CONFIRM_TIMEOUT"
FAILURE_UNEXPECTED_STATE = "UNEXPECTED_STATE"
FAILURE_MOTOR_BUSY = "MOTOR_BUSY"
FAILURE_UNKNOWN = "UNKNOWN"


def start_serial_telemetry(
    port: str,
    baud: int,
    state_dir: Path,
    open_connection: Callable[[], SerialPort] | None = None,
    auto_run_percent: int | None = None,
) -> None:
    """Start the background thread that reads the Arduino and publishes
    readings under ``state_dir``. Fire-and-forget: returns immediately.

    ``auto_run_percent`` (from MOTOR_AUTO_RUN_PERCENT - see
    ``motor_control.auto_run_percent_from_env``) makes the motor run
    continuously at that duty cycle as soon as the link is up, and brings
    it back whenever it drops to SAFE, unless an operator stopped it
    (``jetstan-ev stop-motor``) since this process started. ``None`` (the
    default) keeps motor activation strictly human-invoked.

    ``open_connection`` defaults to a real USB-serial connection (via
    ``software.infrastructure.hardware.serial_port.open_real_serial_port``)
    - pass a :class:`~software.infrastructure.hardware.serial_port.SimulatedSerialPort`
    factory instead to run this exact function, unmodified, against
    scripted telemetry (see ``testbench/``). Everything below this point
    - the ARM/TEST/SAFE sequencing, telemetry parsing, replay protection
    - only ever talks to whatever ``open_connection()`` returns through
    the minimal :class:`~software.infrastructure.hardware.serial_port.SerialPort`
    surface, never to pyserial directly.

    No-ops (logs and returns) if ``pyserial`` isn't importable AND no
    explicit ``open_connection`` was supplied - callers are expected to
    run ``dependencies.ensure_pyserial_installed()`` first (see the
    ``bootstrap_environment`` DAG task), but a missing library here must
    degrade gracefully, not crash startup. A caller that supplies its own
    ``open_connection`` (the testbench) never needs pyserial installed at
    all.
    """
    if open_connection is None:
        if importlib.util.find_spec("serial") is None:
            logger.error(
                "pyserial is not installed; real sensor telemetry unavailable "
                "(the bootstrap_environment DAG task should have installed "
                "it - check its logs)."
            )
            return
        open_connection = lambda: open_real_serial_port(port, baud, _READ_TIMEOUT_SECONDS)  # noqa: E731

    thread = threading.Thread(
        target=_run_forever, args=(open_connection, state_dir, auto_run_percent), daemon=True
    )
    thread.start()
    logger.info("Serial telemetry reader started on %s @ %d baud", port, baud)
    if auto_run_percent is not None:
        logger.info("Motor auto-run enabled: continuous %d%% once the Arduino link is up.", auto_run_percent)


def _run_forever(
    open_connection: Callable[[], SerialPort], state_dir: Path, auto_run_percent: int | None = None
) -> None:
    while True:
        try:
            _read_and_publish_forever(open_connection, state_dir, auto_run_percent)
        except Exception:  # noqa: BLE001 - a disconnect/bad line must never kill this loop
            logger.exception(
                "Serial telemetry read failed; reconnecting in %ss.",
                _RECONNECT_DELAY_SECONDS,
            )
        time.sleep(_RECONNECT_DELAY_SECONDS)


def _read_and_publish_forever(
    open_connection: Callable[[], SerialPort], state_dir: Path, auto_run_percent: int | None = None
) -> None:
    target_path = state_dir / TELEMETRY_FILENAME
    last_forwarded_command_at = 0.0
    last_seen_test_request_at = 0.0
    active_test: _TestSequence | None = None
    # Auto-run bookkeeping (unused unless auto_run_percent is set). The
    # target follows the operator: after a dashboard/CLI speed change, a
    # drop-out brings the motor back at that speed, not the boot default.
    operator_stopped = False
    next_auto_run_at = time.time() + _AUTO_RUN_INITIAL_DELAY_SECONDS
    run_target = auto_run_percent

    _invalidate_pre_existing_test_request(state_dir)

    with open_connection() as connection:
        while True:
            had_sequence = active_test is not None
            raw_line = connection.readline()
            if raw_line:
                reading = _parse_line(raw_line)
                if reading is not None:
                    atomic_write(target_path, json.dumps(reading))
                else:
                    _publish_motor_state(state_dir, raw_line)
                    active_test = _handle_non_telemetry_line(
                        connection, state_dir, active_test, raw_line
                    )

            # Checked every loop iteration (at most every _READ_TIMEOUT_SECONDS,
            # since readline() above blocks up to that long when the Arduino's
            # quiet) - responsive enough for a speed slider without a second
            # thread contending for the same connection.
            last_forwarded_command_at = _forward_pending_motor_command(
                connection, state_dir, last_forwarded_command_at
            )

            if active_test is None:
                active_test, last_seen_test_request_at = _start_test_if_requested(
                    connection, state_dir, last_seen_test_request_at
                )
                operator_stopped = _operator_intent(active_test, operator_stopped)
                run_target = _run_target(active_test, run_target)
            elif active_test.stage == _STAGE_RUNNING:
                # Continuous run: a new request is still picked up (a stop,
                # or a speed change - see _start_test_if_requested), and the
                # heartbeat keeps going otherwise.
                preempting, last_seen_test_request_at = _start_test_if_requested(
                    connection, state_dir, last_seen_test_request_at, motor_running=active_test
                )
                if preempting is not None:
                    active_test = preempting
                    operator_stopped = _operator_intent(active_test, operator_stopped)
                    run_target = _run_target(active_test, run_target)
                else:
                    active_test = _tick_test_sequence(connection, state_dir, active_test)
            else:
                active_test = _tick_test_sequence(connection, state_dir, active_test)

            if run_target is not None and auto_run_percent is not None and active_test is None:
                now = time.time()
                if had_sequence:
                    # A sequence just ended (stopped, failed, or the Arduino
                    # dropped to SAFE) - back off before trying again.
                    next_auto_run_at = max(next_auto_run_at, now + _AUTO_RUN_RETRY_SECONDS)
                elif not operator_stopped and now >= next_auto_run_at:
                    logger.info("Motor auto-run: starting continuous run at %d%%.", run_target)
                    active_test = _begin_sequence(connection, _auto_run_request(run_target))
                    next_auto_run_at = now + _AUTO_RUN_RETRY_SECONDS


def _forward_pending_motor_command(
    connection: SerialPort, state_dir: Path, last_forwarded_command_at: float
) -> float:
    command = read_pending_command(state_dir)
    if command is None or command.timestamp <= last_forwarded_command_at:
        return last_forwarded_command_at

    line = f'{_COMMAND_PREFIX}{{"speed":{command.speed_percent}}}\n'
    connection.write(line.encode("ascii"))
    logger.info("Forwarded motor speed command: %d%%", command.speed_percent)
    return command.timestamp


def _parse_line(raw_line: bytes) -> dict | None:
    try:
        text = raw_line.decode("utf-8", errors="ignore").strip()
    except Exception:  # noqa: BLE001
        return None
    if not text.startswith(_TELEMETRY_PREFIX):
        return None  # boot banner / unrelated noise on the line, not a telemetry frame
    try:
        payload = json.loads(text[len(_TELEMETRY_PREFIX):])
        return {
            "timestamp": time.time(),
            "pack_voltage_v": float(payload["v"]),
            "pack_temp_c": float(payload["t"]),
            # Absent entirely on an older, not-yet-updated firmware build
            # (a transitional flash window) - None means "unknown
            # validity", never silently treated as either true or false;
            # see telemetry_store.py's own RealSensorReading docstring.
            "pack_temp_valid": payload.get("t_valid"),
        }
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        logger.warning("Malformed telemetry line, ignoring: %r", text)
        return None


# ---- Bounded motor test sequencing ----
#
# Drives motor_test.ino's own state machine (see that file's header
# comment) through exactly the path it expects: PING (confirm identity)
# -> ARM -> TEST:<percent>:<seconds> -> wait for SAFE. Every stage has
# its own deadline; anything unexpected - a rejection, a timeout, a
# disconnect - writes a FAIL result and gives up on this request. There
# is never more than one sequence active at a time.


def _parse_state_line(text: str) -> tuple[str, int] | None:
    if not text.startswith(_STATE_PREFIX):
        return None
    parts = text[len(_STATE_PREFIX):].split(":")
    if len(parts) != 2 or parts[0] not in ("SAFE", "ARMED", "RUNNING"):
        return None
    try:
        return parts[0], int(parts[1])
    except ValueError:
        return None


def _parse_pong_line(text: str) -> tuple[str, str] | None:
    if not text.startswith(_PONG_PREFIX):
        return None
    parts = text[len(_PONG_PREFIX):].split(":")
    if len(parts) != 2:
        return None
    return parts[0], parts[1]


def _handle_non_telemetry_line(
    connection: SerialPort,
    state_dir: Path,
    active_test: "_TestSequence | None",
    raw_line: bytes,
) -> "_TestSequence | None":
    if active_test is None:
        return None

    try:
        text = raw_line.decode("utf-8", errors="ignore").strip()
    except Exception:  # noqa: BLE001
        return active_test

    if active_test.stage == "awaiting_pong":
        pong = _parse_pong_line(text)
        if pong is None:
            return active_test  # not the line we're waiting for - keep waiting
        firmware_version, board = pong
        logger.info("Arduino identity: firmware=%s board=%s", firmware_version, board)
        active_test.firmware_version = firmware_version
        active_test.board = board
        logger.info("Sending ARM")
        connection.write(b"ARM\n")
        active_test.stage = "awaiting_armed"
        active_test.deadline = time.time() + _ARM_CONFIRM_TIMEOUT_SECONDS
        # See _tick_test_sequence's own heartbeat check, run immediately
        # after this in the same loop iteration (_read_and_publish_forever
        # calls it unconditionally whenever active_test is not None,
        # right after this function returns - no read in between). Without
        # this reset, last_heartbeat is still its dataclass default of
        # 0.0 on the very first tick after a fresh sequence, so the
        # heartbeat check ("now - last_heartbeat >= 1.0") is always true
        # here and fires immediately: a redundant STATUS gets sent right
        # behind ARM, Arduino legitimately replies STATE:ARMED:0 to
        # *both*, and the second (stale, still-queued) reply then arrives
        # after this stage has already advanced - misread as a rejection
        # of whatever command comes next. Confirmed on real hardware:
        # 100% reproducible every single run, exactly because 0.0 always
        # trips the heartbeat on this very first opportunity.
        active_test.last_heartbeat = time.time()
        return active_test

    state = _parse_state_line(text)
    if state is None:
        return active_test  # unrelated line (or noise) - keep waiting
    state_name, reported_percent = state

    if active_test.stage == "awaiting_armed":
        if state_name == "ARMED":
            logger.info("Arduino state: ARMED")
            request = active_test.request
            if request.mode == MODE_RUN:
                logger.info("Sending RUN:%d", request.target_percent)
                connection.write(f"RUN:{request.target_percent}\n".encode("ascii"))
            else:
                logger.info("Sending TEST:%d:%d", request.target_percent, request.duration_seconds)
                connection.write(
                    f"TEST:{request.target_percent}:{request.duration_seconds}\n".encode("ascii")
                )
            active_test.stage = "awaiting_running"
            active_test.deadline = time.time() + _TEST_CONFIRM_TIMEOUT_SECONDS
            # Same reasoning as the ARM transition above - prevents a
            # heartbeat sent moments before this transition from being
            # immediately followed by another one in this same iteration.
            active_test.last_heartbeat = time.time()
            return active_test
        return _fail_test(state_dir, active_test, f"expected ARMED, Arduino reported {state_name}")

    if active_test.stage == "awaiting_running":
        if state_name == "RUNNING" and active_test.request.mode == MODE_RUN:
            if reported_percent != active_test.request.target_percent:
                # A heartbeat reply sent before a speed change - keep
                # waiting for the new speed. (If the firmware never takes
                # it, this stage times out like any other.)
                return active_test
            return _confirm_continuous_run(state_dir, active_test, reported_percent)
        if state_name == "RUNNING":
            logger.info("Arduino state: RUNNING")
            active_test.stage = "awaiting_stopped"
            active_test.deadline = (
                time.time() + active_test.request.duration_seconds + _STOP_CONFIRM_MARGIN_SECONDS
            )
            return active_test
        return _fail_test(
            state_dir, active_test, f"TEST command rejected - Arduino reported {state_name}"
        )

    if active_test.stage == "awaiting_stopped":
        if state_name == "SAFE":
            return _pass_test(state_dir, active_test)
        return active_test  # still running or an intermediate report - keep waiting for SAFE

    if active_test.stage == _STAGE_RUNNING:
        if state_name == "SAFE":
            # Nobody asked to stop (a stop request replaces this sequence
            # before its SAFE arrives): the Arduino stopped on its own -
            # its watchdog, a reset, or a power glitch. Only auto-run
            # (MOTOR_AUTO_RUN_PERCENT) starts it again, after a back-off;
            # otherwise starting the motor stays a human decision.
            logger.warning(
                "Continuous motor run at %d%% ended: Arduino reported SAFE without a stop "
                "request (watchdog, reset, or power loss).",
                active_test.request.target_percent,
            )
            return None
        return active_test  # STATE:RUNNING heartbeat replies - still running

    return active_test


def _invalidate_pre_existing_test_request(state_dir: Path) -> None:
    """Unconditionally discard any motor test request already on disk
    before this connection's read loop ever starts.

    This is the real, structural fix for "a command must not survive a
    reboot/reconnect" - not just the age check below. The age check
    alone has a gap: a request written moments before a restart (an
    OTA-triggered restart racing a manual test, say) would still be
    *within* _MAX_TEST_REQUEST_AGE_SECONDS after the new process comes
    up, and would otherwise be replayed as if freshly issued. A request
    is only ever meant to be consumed by the exact serial session that
    was running when it was written; any session boundary - a full
    reboot, an agent restart, or even a mid-operation serial reconnect
    (see _run_forever's own retry loop, which calls this again on every
    reconnect too) - ends that session, so a command existing from
    before it starts is never itself authorization to act on it (see
    motor_control.py's own module docstring).
    """
    if read_pending_test_request(state_dir) is None:
        return
    logger.warning(
        "Boot invalidation: discarding a motor test request found already on disk "
        "at connection start - a command from a previous session is never automatic "
        "authorization to run the motor."
    )
    clear_pending_test_request(state_dir)


def _classify_failure_reason(stage: str, detail: str) -> str:
    """Map a failed test sequence's (stage, detail) to a short, fixed,
    machine-checkable label - see the FAILURE_* constants above."""
    timed_out = "timed out" in detail
    if stage == "awaiting_pong":
        return FAILURE_ARDUINO_NOT_RESPONDING if timed_out else FAILURE_UNEXPECTED_STATE
    if stage == "awaiting_armed":
        return FAILURE_ARM_TIMEOUT if timed_out else FAILURE_UNEXPECTED_STATE
    if stage == "awaiting_running":
        return FAILURE_TEST_TIMEOUT if timed_out else FAILURE_TEST_REJECTED
    if stage == "awaiting_stopped":
        return FAILURE_STOP_CONFIRM_TIMEOUT if timed_out else FAILURE_UNEXPECTED_STATE
    return FAILURE_UNKNOWN  # pragma: no cover - every real stage is covered above


def _start_test_if_requested(
    connection: SerialPort,
    state_dir: Path,
    last_seen_test_request_at: float,
    motor_running: "_TestSequence | None" = None,
) -> tuple["_TestSequence | None", float]:
    request = read_pending_test_request(state_dir)
    if request is None or request.timestamp <= last_seen_test_request_at:
        return None, last_seen_test_request_at

    age_seconds = time.time() - request.timestamp
    if age_seconds > _MAX_TEST_REQUEST_AGE_SECONDS:
        # Defense in depth alongside _invalidate_pre_existing_test_request
        # above (which already handles the reboot/reconnect case) - this
        # catches a request that somehow arrives mid-session but is
        # already old (e.g. a large clock jump). A command existing on
        # disk is never, by itself, authorization to act on it - see
        # motor_control.py's own module docstring.
        logger.warning(
            "Ignoring stale motor test request (%.0fs old, max age %.0fs) - "
            "a command left over from before this boot is never automatic "
            "authorization to run the motor.",
            age_seconds,
            _MAX_TEST_REQUEST_AGE_SECONDS,
        )
        clear_pending_test_request(state_dir)
        return None, request.timestamp

    if request.mode == MODE_STOP:
        logger.info("Motor stop requested (request_id=%s) - sending STOP", request.request_id)
        connection.write(b"STOP\n")
        now = time.time()
        sequence = _TestSequence(
            request=request,
            stage="awaiting_stopped",
            deadline=now + _STOP_CONFIRM_MARGIN_SECONDS,
            last_heartbeat=now,  # STOP's own SAFE reply is the confirmation - no STATUS needed yet
        )
        return sequence, request.timestamp

    if motor_running is not None and request.mode == MODE_RUN:
        # Speed change on an already-running continuous run: straight to
        # RUN:<pct> (motor_test.ino accepts it while running continuously)
        # - no PING/ARM, and no stop in between.
        logger.info(
            "Changing continuous run speed: %d%% -> %d%% (request_id=%s)",
            motor_running.request.target_percent,
            request.target_percent,
            request.request_id,
        )
        connection.write(f"RUN:{request.target_percent}\n".encode("ascii"))
        now = time.time()
        sequence = _TestSequence(
            request=request,
            stage="awaiting_running",
            deadline=now + _TEST_CONFIRM_TIMEOUT_SECONDS,
            last_heartbeat=now,
            firmware_version=motor_running.firmware_version,
            board=motor_running.board,
        )
        return sequence, request.timestamp

    if motor_running is not None:
        detail = (
            f"motor is already running continuously at {motor_running.request.target_percent}% "
            "- stop it first (jetstan-ev stop-motor)"
        )
        logger.warning("Rejecting %s request: %s", request.mode, detail)
        _record_result(
            state_dir, request, passed=False, final_state=_STAGE_RUNNING, detail=detail,
            reason_code=FAILURE_MOTOR_BUSY,
        )
        return None, request.timestamp

    if request.mode == MODE_RUN:
        logger.info(
            "Continuous motor run requested: %d%% (request_id=%s)",
            request.target_percent,
            request.request_id,
        )
    else:
        logger.info(
            "Motor test requested: %d%% for %ds (request_id=%s)",
            request.target_percent,
            request.duration_seconds,
            request.request_id,
        )
    return _begin_sequence(connection, request), request.timestamp


def _begin_sequence(connection: SerialPort, request: MotorTestRequest) -> "_TestSequence":
    """Start a test/run handshake: PING first, to confirm the Arduino's
    identity before anything else is sent."""
    logger.info("Request accepted - querying Arduino identity.")
    connection.write(b"PING\n")
    return _TestSequence(
        request=request,
        stage="awaiting_pong",
        deadline=time.time() + _PONG_TIMEOUT_SECONDS,
    )


def _auto_run_request(percent: int) -> MotorTestRequest:
    """An in-memory MODE_RUN request for auto-run - never written to disk,
    so boot invalidation and the request-file age check don't apply."""
    return MotorTestRequest(
        timestamp=time.time(),
        target_percent=percent,
        duration_seconds=0,
        request_id=f"auto-run-{uuid.uuid4().hex}",
        mode=MODE_RUN,
    )


def _publish_motor_state(state_dir: Path, raw_line: bytes) -> None:
    """Record any STATE:<name>:<percent> line the Arduino sends - the
    dashboard's confirmed motor state (see motor_control.read_motor_state)."""
    try:
        state = _parse_state_line(raw_line.decode("utf-8", errors="ignore").strip())
    except Exception:  # noqa: BLE001
        return
    if state is not None:
        write_motor_state(state_dir, state[0], state[1])


def _run_target(sequence: "_TestSequence | None", current: int | None) -> int | None:
    """The speed auto-run brings the motor back at: the latest requested
    continuous-run speed, once there is one."""
    if sequence is not None and sequence.request.mode == MODE_RUN:
        return sequence.request.target_percent
    return current


def _operator_intent(sequence: "_TestSequence | None", operator_stopped: bool) -> bool:
    """A stop request pauses auto-run for the rest of this process; an
    explicit run request resumes it. Anything else leaves it unchanged."""
    if sequence is None:
        return operator_stopped
    if sequence.request.mode == MODE_STOP:
        return True
    if sequence.request.mode == MODE_RUN:
        return False
    return operator_stopped


def _tick_test_sequence(
    connection: SerialPort, state_dir: Path, active_test: "_TestSequence"
) -> "_TestSequence | None":
    now = time.time()
    if now >= active_test.deadline:
        return _fail_test(state_dir, active_test, f"timed out waiting for stage '{active_test.stage}'")

    if now - active_test.last_heartbeat >= _HEARTBEAT_INTERVAL_SECONDS:
        connection.write(b"STATUS\n")
        active_test.last_heartbeat = now

    return active_test


def _record_result(
    state_dir: Path,
    request: MotorTestRequest,
    *,
    passed: bool,
    final_state: str,
    detail: str,
    reason_code: str | None = None,
    firmware_version: str | None = None,
    board: str | None = None,
) -> None:
    write_test_result(
        state_dir,
        request_timestamp=request.timestamp,
        request_id=request.request_id,
        passed=passed,
        final_state=final_state,
        detail=detail,
        reason_code=reason_code,
        firmware_version=firmware_version,
        board=board,
    )


def _confirm_continuous_run(
    state_dir: Path, active_test: "_TestSequence", reported_percent: int
) -> "_TestSequence":
    """RUNNING confirmed for a MODE_RUN request: report success to the
    caller now (it's waiting), then stay in _STAGE_RUNNING - no deadline,
    the loop keeps heartbeating until a stop or speed change preempts it,
    or the Arduino reports SAFE on its own. Reports the speed the Arduino
    itself confirmed: if it ignored an out-of-range speed change, that's
    the old speed, never the one merely requested."""
    percent = reported_percent
    logger.info("Arduino state: RUNNING - motor running continuously at %d%%.", percent)
    _record_result(
        state_dir,
        active_test.request,
        passed=True,
        final_state="RUNNING",
        detail=f"running continuously at {percent}%",
        firmware_version=active_test.firmware_version,
        board=active_test.board,
    )
    active_test.stage = _STAGE_RUNNING
    active_test.deadline = math.inf
    return active_test


def _pass_test(state_dir: Path, active_test: "_TestSequence") -> None:
    logger.info("Arduino state: SAFE")
    request = active_test.request
    if request.mode == MODE_STOP:
        logger.info("Motor stopped (SAFE).")
        detail = "motor stopped"
    else:
        logger.info(
            "Motor test completed: PASS (%d%% for %ds).",
            request.target_percent,
            request.duration_seconds,
        )
        detail = "completed normally"
    _record_result(
        state_dir,
        request,
        passed=True,
        final_state="SAFE",
        detail=detail,
        firmware_version=active_test.firmware_version,
        board=active_test.board,
    )
    return None


def _fail_test(state_dir: Path, active_test: "_TestSequence", detail: str) -> None:
    reason_code = _classify_failure_reason(active_test.stage, detail)
    logger.warning("Motor %s FAILED: %s (%s)", active_test.request.mode, detail, reason_code)
    _record_result(
        state_dir,
        active_test.request,
        passed=False,
        final_state=active_test.stage,
        detail=detail,
        reason_code=reason_code,
        firmware_version=active_test.firmware_version,
        board=active_test.board,
    )
    return None
