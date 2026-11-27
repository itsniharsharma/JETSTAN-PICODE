"""``jetstan-ev`` console script.

Subcommands: ``test-motor`` (bounded, auto-stops after its duration),
``run-motor`` (continuous, until ``stop-motor``) and ``stop-motor``.
None of them is ever called by OTA installation, firmware flashing,
activation, or any health check - see ``software/deployment/pipeline.py``
and ``motor_test.ino``'s own header comment on why motor activation must
always be a deliberate, human-invoked action, never a side effect of a
software update. A continuous run also ends if jetstan-agent restarts or
loses the serial link (the firmware's watchdog stops the motor within
HOST_TIMEOUT_MS of the heartbeats stopping) - and is only started again
by the agent itself on a device with MOTOR_AUTO_RUN_PERCENT set.

This module only writes a request file and polls for a result -
sending PING/ARM/TEST/STATUS over the serial link itself is entirely
``serial_telemetry.py``'s job (the sole owner of that connection - see
its own module docstring). This file never touches pyserial.
"""

from __future__ import annotations

import argparse
import sys
import time

from software.arduino_updates.config import ArduinoConfig
from software.sensors.motor_control import (
    DEFAULT_RUN_PERCENT,
    MAX_RUN_PERCENT,
    MAX_TEST_DURATION_SECONDS,
    MAX_TEST_TARGET_PERCENT,
    MIN_RUN_PERCENT,
    MIN_TEST_DURATION_SECONDS,
    MIN_TEST_TARGET_PERCENT,
    MotorTestRequest,
    read_test_result,
    write_run_request,
    write_stop_request,
    write_test_request,
)

_POLL_INTERVAL_SECONDS = 0.5
# The CLI's own overall wait - generous relative to serial_telemetry.py's
# worst-case internal timeout chain (PING + ARM confirm + TEST confirm +
# the requested duration + its own stop margin), so a genuine FAIL result
# it writes always has time to arrive before this gives up on its own.
_CLI_TIMEOUT_SECONDS = 20.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jetstan-ev", description="Jetstan EV Software CLI."
    )
    subparsers = parser.add_subparsers(dest="command")

    test_motor = subparsers.add_parser(
        "test-motor",
        help="Run a bounded, explicit motor test. Never invoked automatically.",
    )
    test_motor.add_argument(
        "--target", type=int, required=True, help="Target duty cycle percent."
    )
    test_motor.add_argument(
        "--duration", type=int, required=True, help="Test duration in seconds."
    )

    run_motor = subparsers.add_parser(
        "run-motor",
        help="Run the motor continuously until `jetstan-ev stop-motor`. Never invoked automatically.",
    )
    run_motor.add_argument(
        "--percent",
        type=int,
        default=DEFAULT_RUN_PERCENT,
        help=f"Duty cycle percent (default {DEFAULT_RUN_PERCENT}, max {MAX_RUN_PERCENT}).",
    )

    subparsers.add_parser("stop-motor", help="Stop the motor (STOP -> SAFE).")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "test-motor":
        return _run_test_motor(args.target, args.duration)
    if args.command == "run-motor":
        return _run_motor_continuously(args.percent)
    if args.command == "stop-motor":
        return _stop_motor()
    build_parser().print_help()
    return 1


def _run_test_motor(target: int, duration: int) -> int:
    print("Jetstan EV Motor Test")
    print()

    # Convenience validation only - motor_test.ino enforces the same
    # bounds independently, in firmware, and is the actual safety
    # boundary (see its own header comment). This exists so an operator
    # typo is rejected immediately and clearly, not silently forwarded.
    if not (MIN_TEST_TARGET_PERCENT <= target <= MAX_TEST_TARGET_PERCENT):
        print(
            f"REJECTED: --target must be between {MIN_TEST_TARGET_PERCENT} and "
            f"{MAX_TEST_TARGET_PERCENT} for this firmware build, got {target}."
        )
        return 1
    if not (MIN_TEST_DURATION_SECONDS <= duration <= MAX_TEST_DURATION_SECONDS):
        print(
            f"REJECTED: --duration must be between {MIN_TEST_DURATION_SECONDS} and "
            f"{MAX_TEST_DURATION_SECONDS} seconds for this firmware build, got {duration}."
        )
        return 1

    print(f"Target: {target}%   Duration: {duration}s")
    print()

    config = ArduinoConfig.from_env()
    if not config.enabled:
        print("REJECTED: ARDUINO_ENABLED is not set - nothing to test against.")
        return 1

    request = write_test_request(config.state_dir, target, duration)
    print("Request sent - waiting for jetstan-agent to sequence PING -> ARM -> TEST -> SAFE...")

    result = _wait_for_result(config.state_dir, request)
    return _report(result) if result is not None else _report_no_result()


def _run_motor_continuously(percent: int) -> int:
    print("Jetstan EV Motor Run (continuous)")
    print()
    # Convenience validation only - motor_test.ino's MAX_RUN_PERCENT is
    # the real safety boundary (it silently ignores anything above it).
    if not (MIN_RUN_PERCENT <= percent <= MAX_RUN_PERCENT):
        print(
            f"REJECTED: --percent must be between {MIN_RUN_PERCENT} and "
            f"{MAX_RUN_PERCENT} for this firmware build, got {percent}."
        )
        return 1

    config = ArduinoConfig.from_env()
    if not config.enabled:
        print("REJECTED: ARDUINO_ENABLED is not set - no Arduino to drive.")
        return 1

    print(f"Target: {percent}% (continuous)")
    request = write_run_request(config.state_dir, percent)
    print("Request sent - waiting for jetstan-agent to sequence PING -> ARM -> RUN...")

    result = _wait_for_result(config.state_dir, request)
    if result is None:
        return _report_no_result()
    if not result.get("passed"):
        return _report(result)

    print()
    _print_identity(result)
    print(f"Detail: {result.get('detail')}")
    print()
    print("RESULT: RUNNING")
    print(
        "The motor keeps running until `jetstan-ev stop-motor`. It also stops on its own "
        "within 3s if jetstan-agent stops or the USB link drops (with MOTOR_AUTO_RUN_PERCENT "
        "set, the agent starts it again once the link is back)."
    )
    return 0


def _stop_motor() -> int:
    print("Jetstan EV Motor Stop")
    print()
    config = ArduinoConfig.from_env()
    if not config.enabled:
        print("REJECTED: ARDUINO_ENABLED is not set - no Arduino to drive.")
        return 1

    request = write_stop_request(config.state_dir)
    print("Request sent - waiting for jetstan-agent to send STOP and confirm SAFE...")
    result = _wait_for_result(config.state_dir, request)
    if result is None:
        return _report_no_result()
    if not result.get("passed"):
        return _report(result)
    print()
    print("Final state: SAFE")
    print("RESULT: STOPPED")
    return 0


def _wait_for_result(state_dir, request: MotorTestRequest) -> dict | None:
    deadline = time.monotonic() + _CLI_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        result = read_test_result(state_dir)
        if result is not None and result.get("request_id") == request.request_id:
            return result
        time.sleep(_POLL_INTERVAL_SECONDS)
    return None


def _report_no_result() -> int:
    print()
    print("Final state: unknown (no result received)")
    print(
        "Detail: no result within this CLI's own wait window - is jetstan-agent "
        "running, with an Arduino attached and ARDUINO_ENABLED=true?"
    )
    print()
    print("RESULT: FAIL")
    return 1


def _print_identity(result: dict) -> None:
    firmware_version = result.get("firmware_version")
    board = result.get("board")
    if firmware_version and board:
        print(f"Arduino: firmware={firmware_version} board={board}")


def _report(result: dict) -> int:
    print()
    _print_identity(result)
    print(f"Final state: {result.get('final_state')}")
    print(f"Detail: {result.get('detail')}")
    reason_code = result.get("reason_code")
    if reason_code:
        print(f"Reason: {reason_code}")
    print()

    if result.get("passed"):
        print("RESULT: PASS")
        print(
            "(command-sequence confirmed: Arduino reported ARMED, then RUNNING, then SAFE, "
            "each over its own serial reply - this build has no RPM/encoder/current-sense "
            "feedback, so PASS does NOT by itself confirm the motor physically rotated.)"
        )
        return 0
    print("RESULT: FAIL")
    return 1


if __name__ == "__main__":
    sys.exit(main())
