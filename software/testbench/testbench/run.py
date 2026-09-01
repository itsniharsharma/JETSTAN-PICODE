"""``python -m testbench`` - runs every scenario against the real,
unmodified ``software.sensors.serial_telemetry`` machinery and reports
pass/fail.

    python -m testbench                       # all scenarios
    python -m testbench --scenario normal_operation

Runnable from anywhere once ``jetstan-testbench`` is installed (``pip
install ./testbench`` from this directory, or ``pip install -e
./testbench`` for local dev) - it does not depend on the current working
directory, only on ``software`` and ``testbench`` both being importable.

This is what section 17 of the architecture brief asks for: start
simulated hardware, start the real application logic, feed deterministic
telemetry, execute it, and report failures clearly - using
``start_serial_telemetry`` exactly as ``deployment/pipeline.py`` calls it
in production, just with ``open_connection`` pointed at a
:class:`~testbench.scenarios.ReactiveSimulatedSerialPort` instead of a
real USB port.
"""

from __future__ import annotations

import argparse
import atexit
import shutil
import sys
import tempfile
import time
from pathlib import Path

from software.sensors import motor_control, telemetry_store
from software.sensors.serial_telemetry import start_serial_telemetry
from testbench.scenarios import ALL_SCENARIOS, ReactiveSimulatedSerialPort, Scenario

_SETTLE_SECONDS = 0.3  # extra time for the reader thread to finish processing the LAST line
_DRAIN_TIMEOUT_SECONDS = 15.0  # generous upper bound on draining a scenario's whole scripted queue
_DRAIN_POLL_INTERVAL_SECONDS = 0.01
_MOTOR_TEST_TIMEOUT_SECONDS = 8.0  # generous relative to the real ~2-6s ARM/TEST/SAFE budget


def _new_state_dir() -> Path:
    """A fresh temp state dir, cleaned up at PROCESS exit, not right
    after this scenario returns.

    start_serial_telemetry's reconnect loop (_run_forever) never
    terminates by design - that's correct for production (the real
    agent process owns it for its whole systemd-unit lifetime), but it
    means a testbench run spawns one such thread per scenario, with no
    way to cancel it. Deleting a scenario's state_dir immediately in a
    `finally` block, as an earlier version of this file did, races that
    still-alive thread's own writes/reads against it - confirmed on
    Windows as an intermittent PermissionError (WinError 5) once enough
    scenarios ran in one process for the timing to collide. Deferring
    cleanup to process exit sidesteps the race entirely: by then the
    process (and every daemon thread with it) is going away regardless.
    """
    state_dir = Path(tempfile.mkdtemp(prefix="jetstan-testbench-"))
    atexit.register(shutil.rmtree, state_dir, ignore_errors=True)
    return state_dir


def _wait_for_queue_drained(port: ReactiveSimulatedSerialPort) -> None:
    """Block until the reader thread has popped every scripted line off
    ``port``, or ``_DRAIN_TIMEOUT_SECONDS`` elapses.

    A fixed ``_SETTLE_SECONDS`` sleep alone is only safe if the whole
    scripted queue reliably drains within it - true for a short scenario
    (a handful of lines), false for one with many (e.g. thermal_rise's
    120 ticks): each line's processing includes a real
    ``atomic_write`` (mkdir/write/rename), and that per-line cost is not
    zero - it's just usually small enough to hide behind a short fixed
    sleep on a fast filesystem, and not on a slower one (observed:
    Docker's storage driver was enough to leave 117/120 lines
    unprocessed within 0.3s, so the test read an early, barely-heated
    sample instead of the scenario's actual end state). Polling for the
    real "queue empty" condition removes the guess entirely, for every
    scenario, not just the long ones.
    """
    deadline = time.monotonic() + _DRAIN_TIMEOUT_SECONDS
    while port.has_pending() and time.monotonic() < deadline:
        time.sleep(_DRAIN_POLL_INTERVAL_SECONDS)


def _run_telemetry_scenario(scenario: Scenario) -> tuple[bool, str]:
    state_dir = _new_state_dir()
    port = ReactiveSimulatedSerialPort(scenario)
    start_serial_telemetry("SIM", 0, state_dir, open_connection=lambda: port)
    _wait_for_queue_drained(port)
    # Still needed after the drain-wait above: the LAST line is popped
    # off the queue (has_pending() -> False) slightly before its own
    # atomic_write() finishes landing on disk - this covers that
    # remaining gap, not the whole scenario.
    time.sleep(_SETTLE_SECONDS)
    reading = telemetry_store.read_latest_telemetry(state_dir)

    if scenario.name == "sensor_dropout":
        if reading is None:
            return False, "expected the last real reading still fresh right after it arrived"
        time.sleep(telemetry_store.STALE_AFTER_SECONDS)
        stale_reading = telemetry_store.read_latest_telemetry(state_dir)
        if stale_reading is not None:
            return False, "expected the reading to go stale, but it's still reported live"
        return True, f"reading went stale after {telemetry_store.STALE_AFTER_SECONDS}s as expected"

    if reading is None:
        return False, "expected a live reading, got none"
    if scenario.name == "temperature_sensor_invalid" and reading.pack_temp_valid is not False:
        return False, f"expected pack_temp_valid=False, got {reading.pack_temp_valid!r}"
    if scenario.name == "low_soc" and reading.pack_voltage_v > 340.0:
        return False, f"expected a low pack voltage for a near-empty pack, got {reading.pack_voltage_v}"
    if scenario.name == "thermal_rise" and reading.pack_temp_c < 30.0:
        return False, f"expected sustained heavy load to have raised pack_temp_c, got {reading.pack_temp_c}"
    return True, f"latest reading: {reading}"


def _run_motor_test_scenario(scenario: Scenario, expect_pass: bool, expected_reason: str | None) -> tuple[bool, str]:
    state_dir = _new_state_dir()
    start_serial_telemetry(
        "SIM", 0, state_dir, open_connection=lambda: ReactiveSimulatedSerialPort(scenario)
    )
    time.sleep(_SETTLE_SECONDS)  # let _invalidate_pre_existing_test_request run first
    request = motor_control.write_test_request(state_dir, target_percent=50, duration_seconds=2)

    deadline = time.monotonic() + _MOTOR_TEST_TIMEOUT_SECONDS
    result = None
    while time.monotonic() < deadline:
        result = motor_control.read_test_result(state_dir)
        if result is not None and result.get("request_id") == request.request_id:
            break
        time.sleep(0.1)

    if result is None or result.get("request_id") != request.request_id:
        return False, "no result arrived within the testbench's own wait window"
    if result.get("passed") != expect_pass:
        return False, f"expected passed={expect_pass}, got {result}"
    if expected_reason is not None and result.get("reason_code") != expected_reason:
        return False, f"expected reason_code={expected_reason}, got {result.get('reason_code')}"
    return True, f"result: {result}"


_MOTOR_TEST_EXPECTATIONS = {
    "motor_test_pass": (True, None),
    "motor_test_arduino_not_responding": (False, "ARDUINO_NOT_RESPONDING"),
    "motor_test_arm_rejected": (False, "UNEXPECTED_STATE"),
    "motor_test_test_command_rejected": (False, "TEST_REJECTED"),
}


def run_scenario(name: str) -> tuple[bool, str]:
    scenario = ALL_SCENARIOS[name]()
    if name in _MOTOR_TEST_EXPECTATIONS:
        expect_pass, expected_reason = _MOTOR_TEST_EXPECTATIONS[name]
        return _run_motor_test_scenario(scenario, expect_pass, expected_reason)
    return _run_telemetry_scenario(scenario)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=sorted(ALL_SCENARIOS), help="Run just one scenario.")
    args = parser.parse_args(argv)

    names = [args.scenario] if args.scenario else sorted(ALL_SCENARIOS)
    print(f"Jetstan testbench - {len(names)} scenario(s)\n")

    failures = []
    for name in names:
        try:
            passed, detail = run_scenario(name)
        except Exception as exc:  # noqa: BLE001 - report it as a failure, don't let one bad scenario kill the run
            passed, detail = False, f"raised {type(exc).__name__}: {exc}"
        status = "PASS" if passed else "FAIL"
        print(f"[{status}] {name}: {detail}")
        if not passed:
            failures.append(name)

    print()
    if failures:
        print(f"{len(failures)}/{len(names)} scenario(s) FAILED: {', '.join(failures)}")
        return 1
    print(f"All {len(names)} scenario(s) passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
