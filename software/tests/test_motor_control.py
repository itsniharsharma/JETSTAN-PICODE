"""Tests for software.sensors.motor_control."""

from __future__ import annotations

import json
import time

import pytest

from software.sensors.motor_control import (
    MAX_SPEED_PERCENT,
    MAX_TEST_DURATION_SECONDS,
    MAX_TEST_TARGET_PERCENT,
    MIN_SPEED_PERCENT,
    MIN_TEST_DURATION_SECONDS,
    MIN_TEST_TARGET_PERCENT,
    clear_pending_command,
    clear_pending_test_request,
    read_pending_command,
    read_pending_test_request,
    read_test_result,
    write_speed_command,
    write_test_request,
    write_test_result,
)


def test_write_then_read_round_trips(tmp_path) -> None:
    written = write_speed_command(tmp_path, 42)

    read_back = read_pending_command(tmp_path)

    assert read_back is not None
    assert read_back.speed_percent == 42
    assert read_back.timestamp == written.timestamp


def test_read_returns_none_when_no_command_written_yet(tmp_path) -> None:
    assert read_pending_command(tmp_path) is None


def test_read_returns_none_for_malformed_json(tmp_path) -> None:
    (tmp_path / "motor_command.json").write_text("not json")

    assert read_pending_command(tmp_path) is None


def test_read_returns_none_for_missing_keys(tmp_path) -> None:
    (tmp_path / "motor_command.json").write_text(json.dumps({"timestamp": time.time()}))

    assert read_pending_command(tmp_path) is None


@pytest.mark.parametrize("value", [MIN_SPEED_PERCENT, MAX_SPEED_PERCENT, 50])
def test_write_accepts_boundary_and_mid_range_values(tmp_path, value) -> None:
    command = write_speed_command(tmp_path, value)

    assert command.speed_percent == value


@pytest.mark.parametrize("value", [MIN_SPEED_PERCENT - 1, MAX_SPEED_PERCENT + 1, -100, 1000])
def test_write_raises_for_out_of_range_values(tmp_path, value) -> None:
    with pytest.raises(ValueError):
        write_speed_command(tmp_path, value)


def test_clear_removes_a_pending_command(tmp_path) -> None:
    write_speed_command(tmp_path, 95)

    clear_pending_command(tmp_path)

    assert read_pending_command(tmp_path) is None


def test_clear_is_a_no_op_when_nothing_was_ever_written(tmp_path) -> None:
    clear_pending_command(tmp_path)  # must not raise

    assert read_pending_command(tmp_path) is None


# ---- Bounded motor test request/result IPC ----


def test_write_then_read_test_request_round_trips(tmp_path) -> None:
    written = write_test_request(tmp_path, 10, 5)

    read_back = read_pending_test_request(tmp_path)

    assert read_back is not None
    assert read_back.target_percent == 10
    assert read_back.duration_seconds == 5
    assert read_back.timestamp == written.timestamp


def test_read_test_request_returns_none_when_nothing_written(tmp_path) -> None:
    assert read_pending_test_request(tmp_path) is None


def test_read_test_request_returns_none_for_malformed_json(tmp_path) -> None:
    (tmp_path / "motor_test_request.json").write_text("not json")

    assert read_pending_test_request(tmp_path) is None


def test_clear_pending_test_request_removes_the_file(tmp_path) -> None:
    write_test_request(tmp_path, 10, 5)

    clear_pending_test_request(tmp_path)

    assert read_pending_test_request(tmp_path) is None


def test_clear_pending_test_request_is_a_no_op_when_nothing_was_ever_written(tmp_path) -> None:
    clear_pending_test_request(tmp_path)  # must not raise

    assert read_pending_test_request(tmp_path) is None


@pytest.mark.parametrize("value", [MIN_TEST_TARGET_PERCENT, MAX_TEST_TARGET_PERCENT, 5])
def test_write_test_request_accepts_boundary_and_mid_range_targets(tmp_path, value) -> None:
    request = write_test_request(tmp_path, value, MIN_TEST_DURATION_SECONDS)

    assert request.target_percent == value


@pytest.mark.parametrize(
    "value", [MIN_TEST_TARGET_PERCENT - 1, MAX_TEST_TARGET_PERCENT + 1, 0, 500, -1]
)
def test_write_test_request_rejects_out_of_range_target(tmp_path, value) -> None:
    with pytest.raises(ValueError):
        write_test_request(tmp_path, value, MIN_TEST_DURATION_SECONDS)


@pytest.mark.parametrize(
    "value", [MIN_TEST_DURATION_SECONDS - 1, MAX_TEST_DURATION_SECONDS + 1, 0, 100, -1]
)
def test_write_test_request_rejects_out_of_range_duration(tmp_path, value) -> None:
    with pytest.raises(ValueError):
        write_test_request(tmp_path, MIN_TEST_TARGET_PERCENT, value)


def test_write_then_read_test_result_round_trips(tmp_path) -> None:
    write_test_result(
        tmp_path,
        request_timestamp=123.0,
        passed=True,
        final_state="SAFE",
        detail="completed normally",
        firmware_version="0.1.0",
        board="uno",
        request_id="abc123",
    )

    result = read_test_result(tmp_path)

    assert result == {
        "request_timestamp": 123.0,
        "request_id": "abc123",
        "passed": True,
        "final_state": "SAFE",
        "detail": "completed normally",
        "reason_code": None,
        "firmware_version": "0.1.0",
        "board": "uno",
        "completed_at": result["completed_at"],
    }


def test_write_test_result_records_a_reason_code_on_failure(tmp_path) -> None:
    write_test_result(
        tmp_path,
        request_timestamp=1.0,
        passed=False,
        final_state="awaiting_armed",
        detail="timed out waiting for stage 'awaiting_armed'",
        reason_code="ARM_TIMEOUT",
    )

    result = read_test_result(tmp_path)

    assert result["reason_code"] == "ARM_TIMEOUT"


def test_write_then_read_test_request_includes_a_request_id(tmp_path) -> None:
    request = write_test_request(tmp_path, 10, 5)

    read_back = read_pending_test_request(tmp_path)

    assert request.request_id is not None
    assert read_back.request_id == request.request_id


def test_two_requests_get_different_request_ids(tmp_path) -> None:
    first = write_test_request(tmp_path, 10, 5)
    second = write_test_request(tmp_path, 10, 5)

    assert first.request_id != second.request_id


def test_read_test_result_returns_none_when_nothing_written(tmp_path) -> None:
    assert read_test_result(tmp_path) is None


def test_write_test_result_defaults_identity_to_none(tmp_path) -> None:
    """A request that fails before the PONG stage completes must report
    honestly that identity was never confirmed, not a stale/guessed one."""
    write_test_result(
        tmp_path,
        request_timestamp=1.0,
        passed=False,
        final_state="awaiting_pong",
        detail="timed out waiting for stage 'awaiting_pong'",
    )

    result = read_test_result(tmp_path)

    assert result["firmware_version"] is None
    assert result["board"] is None
