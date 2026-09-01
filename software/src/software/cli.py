"""``jetstan-ev`` console script.

Currently one subcommand: ``test-motor``, the explicitly-invoked, bounded
motor test. Never called by OTA installation, firmware flashing,
activation, or any health check - see ``software/deployment/pipeline.py``
and ``motor_test.ino``'s own header comment on why motor activation must
always be a deliberate, human-invoked action, never a side effect of a
software update.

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
    MAX_TEST_DURATION_SECONDS,
    MAX_TEST_TARGET_PERCENT,
    MIN_TEST_DURATION_SECONDS,
    MIN_TEST_TARGET_PERCENT,
    read_test_result,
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

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "test-motor":
        build_parser().print_help()
        return 1
    return _run_test_motor(args.target, args.duration)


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

    deadline = time.monotonic() + _CLI_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        result = read_test_result(config.state_dir)
        if result is not None and result.get("request_id") == request.request_id:
            return _report(result)
        time.sleep(_POLL_INTERVAL_SECONDS)

    print()
    print("Final state: unknown (no result received)")
    print(
        "Detail: no result within this CLI's own wait window - is jetstan-agent "
        "running, with an Arduino attached and ARDUINO_ENABLED=true?"
    )
    print()
    print("RESULT: FAIL")
    return 1


def _report(result: dict) -> int:
    print()
    firmware_version = result.get("firmware_version")
    board = result.get("board")
    if firmware_version and board:
        print(f"Arduino: firmware={firmware_version} board={board}")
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
