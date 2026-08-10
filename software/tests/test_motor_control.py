"""Tests for software.sensors.motor_control."""

from __future__ import annotations

import json
import time

import pytest

from software.sensors.motor_control import (
    MAX_SPEED_PERCENT,
    MIN_SPEED_PERCENT,
    clear_pending_command,
    read_pending_command,
    write_speed_command,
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
