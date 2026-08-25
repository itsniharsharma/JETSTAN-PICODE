"""Tests for software.cli - the jetstan-ev test-motor entry point.

This command must NEVER touch pyserial directly (serial_telemetry.py is
the sole owner of the connection - see its own module docstring); every
test here mocks only the file-based IPC (write_test_request/
read_test_result), never a serial connection, which is itself part of
what proves this module stays on the correct side of that boundary.
"""

from __future__ import annotations

from software import cli
from software.sensors.motor_control import MotorTestRequest


def _config(mocker, *, enabled=True, state_dir="/var/lib/jetstan"):
    return mocker.patch(
        "software.cli.ArduinoConfig.from_env",
        return_value=mocker.Mock(enabled=enabled, state_dir=state_dir),
    )


def test_rejects_target_above_the_firmware_limit(mocker) -> None:
    _config(mocker)
    write_request = mocker.patch("software.cli.write_test_request")

    result = cli.main(["test-motor", "--target", "500", "--duration", "5"])

    assert result == 1
    write_request.assert_not_called()


def test_rejects_target_at_or_below_zero(mocker) -> None:
    _config(mocker)
    write_request = mocker.patch("software.cli.write_test_request")

    result = cli.main(["test-motor", "--target", "0", "--duration", "5"])

    assert result == 1
    write_request.assert_not_called()


def test_rejects_duration_above_the_firmware_limit(mocker) -> None:
    _config(mocker)
    write_request = mocker.patch("software.cli.write_test_request")

    result = cli.main(["test-motor", "--target", "10", "--duration", "100"])

    assert result == 1
    write_request.assert_not_called()


def test_rejects_duration_at_or_below_zero(mocker) -> None:
    _config(mocker)
    write_request = mocker.patch("software.cli.write_test_request")

    result = cli.main(["test-motor", "--target", "10", "--duration", "-1"])

    assert result == 1
    write_request.assert_not_called()


def test_rejects_when_arduino_support_is_disabled(mocker) -> None:
    _config(mocker, enabled=False)
    write_request = mocker.patch("software.cli.write_test_request")

    result = cli.main(["test-motor", "--target", "10", "--duration", "5"])

    assert result == 1
    write_request.assert_not_called()


def test_reports_pass_when_the_result_arrives(mocker) -> None:
    _config(mocker)
    request = MotorTestRequest(
        timestamp=123.0, target_percent=10, duration_seconds=5, request_id="req-abc"
    )
    mocker.patch("software.cli.write_test_request", return_value=request)
    mocker.patch(
        "software.cli.read_test_result",
        return_value={
            "request_timestamp": 123.0,
            "request_id": "req-abc",
            "passed": True,
            "final_state": "SAFE",
            "detail": "completed normally",
            "firmware_version": "0.1.0",
            "board": "uno",
        },
    )

    result = cli.main(["test-motor", "--target", "10", "--duration", "5"])

    assert result == 0


def test_pass_result_clarifies_it_does_not_confirm_physical_rotation(mocker, capsys) -> None:
    """RESULT: PASS confirms the Arduino's own reported state-machine
    sequence (ARMED -> RUNNING -> SAFE) over serial - this build has no
    RPM/encoder/current-sense feedback, so PASS must never be read as
    proof the motor physically turned. Real incident: exactly this
    ambiguity was mistaken for a working motor path once already."""
    _config(mocker)
    request = MotorTestRequest(
        timestamp=123.0, target_percent=10, duration_seconds=5, request_id="req-abc"
    )
    mocker.patch("software.cli.write_test_request", return_value=request)
    mocker.patch(
        "software.cli.read_test_result",
        return_value={
            "request_timestamp": 123.0,
            "request_id": "req-abc",
            "passed": True,
            "final_state": "SAFE",
            "detail": "completed normally",
            "firmware_version": "0.1.0",
            "board": "uno",
        },
    )

    cli.main(["test-motor", "--target", "10", "--duration", "5"])

    output = capsys.readouterr().out
    assert "does NOT" in output
    assert "physically rotated" in output


def test_reports_fail_when_the_result_says_so(mocker) -> None:
    _config(mocker)
    request = MotorTestRequest(
        timestamp=123.0, target_percent=10, duration_seconds=5, request_id="req-abc"
    )
    mocker.patch("software.cli.write_test_request", return_value=request)
    mocker.patch(
        "software.cli.read_test_result",
        return_value={
            "request_timestamp": 123.0,
            "request_id": "req-abc",
            "passed": False,
            "final_state": "awaiting_armed",
            "detail": "timed out waiting for stage 'awaiting_armed'",
            "reason_code": "ARM_TIMEOUT",
            "firmware_version": None,
            "board": None,
        },
    )

    result = cli.main(["test-motor", "--target", "10", "--duration", "5"])

    assert result == 1


def test_reports_the_reason_code_on_failure(mocker, capsys) -> None:
    _config(mocker)
    request = MotorTestRequest(
        timestamp=123.0, target_percent=10, duration_seconds=5, request_id="req-abc"
    )
    mocker.patch("software.cli.write_test_request", return_value=request)
    mocker.patch(
        "software.cli.read_test_result",
        return_value={
            "request_timestamp": 123.0,
            "request_id": "req-abc",
            "passed": False,
            "final_state": "awaiting_armed",
            "detail": "timed out waiting for stage 'awaiting_armed'",
            "reason_code": "ARM_TIMEOUT",
            "firmware_version": None,
            "board": None,
        },
    )

    cli.main(["test-motor", "--target", "10", "--duration", "5"])

    assert "ARM_TIMEOUT" in capsys.readouterr().out


def test_ignores_a_stale_result_from_a_previous_request(mocker) -> None:
    """A result file left over from an earlier CLI invocation must never
    be mistaken for this one's - only a result whose request_id matches
    counts, even if some other field (e.g. an old, coincidentally-similar
    timestamp) might otherwise look plausible."""
    _config(mocker)
    request = MotorTestRequest(
        timestamp=999.0, target_percent=10, duration_seconds=5, request_id="req-current"
    )
    mocker.patch("software.cli.write_test_request", return_value=request)
    mocker.patch(
        "software.cli.read_test_result",
        return_value={
            "request_timestamp": 111.0,
            "request_id": "req-old-and-unrelated",
            "passed": True,
            "final_state": "SAFE",
            "detail": "old",
        },
    )
    mocker.patch("software.cli.time.sleep")
    mocker.patch(
        "software.cli.time.monotonic",
        side_effect=[0.0, 0.0, cli._CLI_TIMEOUT_SECONDS + 1],
    )

    result = cli.main(["test-motor", "--target", "10", "--duration", "5"])

    assert result == 1


def test_times_out_and_reports_fail_when_no_result_ever_arrives(mocker) -> None:
    _config(mocker)
    request = MotorTestRequest(
        timestamp=123.0, target_percent=10, duration_seconds=5, request_id="req-abc"
    )
    mocker.patch("software.cli.write_test_request", return_value=request)
    mocker.patch("software.cli.read_test_result", return_value=None)
    mocker.patch("software.cli.time.sleep")
    mocker.patch(
        "software.cli.time.monotonic",
        side_effect=[0.0, 0.0, cli._CLI_TIMEOUT_SECONDS + 1],
    )

    result = cli.main(["test-motor", "--target", "10", "--duration", "5"])

    assert result == 1


def test_no_subcommand_prints_help_and_exits_nonzero() -> None:
    assert cli.main([]) == 1
