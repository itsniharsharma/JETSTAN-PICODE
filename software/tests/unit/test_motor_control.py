"""Unit tests for software.sensors.motor_control - pure file-based IPC,
no hardware, no serial. Was previously untested."""

from __future__ import annotations

import pytest

from software.sensors import motor_control


def test_write_and_read_speed_command_round_trips(tmp_path) -> None:
    written = motor_control.write_speed_command(tmp_path, 42)

    read_back = motor_control.read_pending_command(tmp_path)

    assert read_back is not None
    assert read_back.speed_percent == 42
    assert read_back.timestamp == written.timestamp


def test_read_pending_command_returns_none_when_absent(tmp_path) -> None:
    assert motor_control.read_pending_command(tmp_path) is None


@pytest.mark.parametrize("speed", [-1, 101])
def test_write_speed_command_rejects_out_of_range_values(tmp_path, speed: int) -> None:
    with pytest.raises(ValueError, match="between"):
        motor_control.write_speed_command(tmp_path, speed)


def test_clear_pending_command_is_a_safe_no_op_when_nothing_was_written(tmp_path) -> None:
    motor_control.clear_pending_command(tmp_path)  # must not raise


def test_clear_pending_command_removes_a_real_command(tmp_path) -> None:
    motor_control.write_speed_command(tmp_path, 10)

    motor_control.clear_pending_command(tmp_path)

    assert motor_control.read_pending_command(tmp_path) is None


def test_read_pending_command_ignores_malformed_file(tmp_path) -> None:
    (tmp_path / motor_control.COMMAND_FILENAME).write_text("not json at all")

    assert motor_control.read_pending_command(tmp_path) is None


def test_write_and_read_test_request_round_trips(tmp_path) -> None:
    request = motor_control.write_test_request(tmp_path, target_percent=50, duration_seconds=3)

    read_back = motor_control.read_pending_test_request(tmp_path)

    assert read_back is not None
    assert read_back.target_percent == 50
    assert read_back.duration_seconds == 3
    assert read_back.request_id == request.request_id
    assert read_back.request_id is not None  # always assigned a real uuid, never left None


@pytest.mark.parametrize("target,duration", [(0, 3), (96, 3), (50, 0), (50, 6)])
def test_write_test_request_rejects_out_of_range(tmp_path, target: int, duration: int) -> None:
    with pytest.raises(ValueError):
        motor_control.write_test_request(tmp_path, target_percent=target, duration_seconds=duration)


def test_clear_pending_test_request_removes_it(tmp_path) -> None:
    motor_control.write_test_request(tmp_path, target_percent=50, duration_seconds=2)

    motor_control.clear_pending_test_request(tmp_path)

    assert motor_control.read_pending_test_request(tmp_path) is None


def test_write_and_read_test_result_round_trips(tmp_path) -> None:
    motor_control.write_test_result(
        tmp_path,
        request_timestamp=123.0,
        passed=True,
        final_state="SAFE",
        detail="completed normally",
        firmware_version="1.0.0",
        board="uno",
        request_id="abc123",
    )

    result = motor_control.read_test_result(tmp_path)

    assert result is not None
    assert result["passed"] is True
    assert result["final_state"] == "SAFE"
    assert result["firmware_version"] == "1.0.0"
    assert result["request_id"] == "abc123"


def test_write_test_result_omits_identity_on_a_failure_before_pong() -> None:
    """firmware_version/board must stay None when the PONG stage never
    completed - a request that fails before identity is known must not
    report a stale or guessed identity (see write_test_result's own
    docstring)."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        state_dir = Path(d)
        motor_control.write_test_result(
            state_dir, request_timestamp=1.0, passed=False, final_state="awaiting_pong",
            detail="timed out", reason_code="ARDUINO_NOT_RESPONDING",
        )
        result = motor_control.read_test_result(state_dir)

    assert result["firmware_version"] is None
    assert result["board"] is None
    assert result["reason_code"] == "ARDUINO_NOT_RESPONDING"


def test_read_test_result_returns_none_when_absent(tmp_path) -> None:
    assert motor_control.read_test_result(tmp_path) is None


# ---- Continuous run / stop requests (same request slot as the test) ----


def test_run_request_defaults_to_70_percent_and_round_trips(tmp_path) -> None:
    request = motor_control.write_run_request(tmp_path)

    read_back = motor_control.read_pending_test_request(tmp_path)

    assert request.target_percent == 70
    assert read_back is not None
    assert read_back.mode == motor_control.MODE_RUN
    assert read_back.target_percent == 70
    assert read_back.request_id == request.request_id


@pytest.mark.parametrize("percent", [0, 101, -5])
def test_run_request_rejects_out_of_range(tmp_path, percent: int) -> None:
    with pytest.raises(ValueError, match="between"):
        motor_control.write_run_request(tmp_path, percent)


def test_stop_request_round_trips(tmp_path) -> None:
    request = motor_control.write_stop_request(tmp_path)

    read_back = motor_control.read_pending_test_request(tmp_path)

    assert read_back is not None
    assert read_back.mode == motor_control.MODE_STOP
    assert read_back.request_id == request.request_id


def test_request_file_without_a_mode_is_a_bounded_test(tmp_path) -> None:
    """A request written by an older build (no "mode" key) must still be
    read as the bounded test it always was - never as a continuous run."""
    (tmp_path / motor_control.TEST_REQUEST_FILENAME).write_text(
        '{"timestamp": 1.0, "target_percent": 50, "duration_seconds": 3, "request_id": "abc"}'
    )

    read_back = motor_control.read_pending_test_request(tmp_path)

    assert read_back is not None
    assert read_back.mode == motor_control.MODE_TEST


def test_request_file_with_an_unknown_mode_is_ignored(tmp_path) -> None:
    (tmp_path / motor_control.TEST_REQUEST_FILENAME).write_text(
        '{"timestamp": 1.0, "target_percent": 50, "duration_seconds": 3, "request_id": "abc", "mode": "spin"}'
    )

    assert motor_control.read_pending_test_request(tmp_path) is None
