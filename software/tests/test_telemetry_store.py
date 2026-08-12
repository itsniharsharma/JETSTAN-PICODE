"""Tests for software.sensors.telemetry_store."""

from __future__ import annotations

import json
import time

from software.sensors.telemetry_store import read_latest_telemetry


def _write(tmp_path, payload: dict) -> None:
    (tmp_path / "latest_telemetry.json").write_text(json.dumps(payload))


def test_returns_none_when_file_missing(tmp_path) -> None:
    assert read_latest_telemetry(tmp_path) is None


def test_returns_none_when_file_is_malformed_json(tmp_path) -> None:
    (tmp_path / "latest_telemetry.json").write_text("not json")

    assert read_latest_telemetry(tmp_path) is None


def test_returns_none_when_required_keys_missing(tmp_path) -> None:
    _write(tmp_path, {"timestamp": time.time(), "pack_voltage_v": 12.0})

    assert read_latest_telemetry(tmp_path) is None


def test_returns_reading_when_fresh(tmp_path) -> None:
    _write(
        tmp_path,
        {"timestamp": time.time(), "pack_voltage_v": 12.34, "pack_temp_c": 25.6},
    )

    reading = read_latest_telemetry(tmp_path)

    assert reading is not None
    assert reading.pack_voltage_v == 12.34
    assert reading.pack_temp_c == 25.6


def test_pack_temp_valid_defaults_to_none_when_absent(tmp_path) -> None:
    """An older firmware build that predates this field, or a malformed
    value, must read as 'unknown' - never silently coerced to True."""
    _write(
        tmp_path,
        {"timestamp": time.time(), "pack_voltage_v": 12.34, "pack_temp_c": 25.6},
    )

    reading = read_latest_telemetry(tmp_path)

    assert reading.pack_temp_valid is None


def test_pack_temp_valid_true_means_a_real_reading_was_obtained(tmp_path) -> None:
    _write(
        tmp_path,
        {
            "timestamp": time.time(),
            "pack_voltage_v": 12.34,
            "pack_temp_c": 25.6,
            "pack_temp_valid": True,
        },
    )

    assert read_latest_telemetry(tmp_path).pack_temp_valid is True


def test_pack_temp_valid_false_means_the_sensor_has_never_produced_a_real_reading(tmp_path) -> None:
    _write(
        tmp_path,
        {
            "timestamp": time.time(),
            "pack_voltage_v": 0.0,
            "pack_temp_c": 25.0,
            "pack_temp_valid": False,
        },
    )

    reading = read_latest_telemetry(tmp_path)

    assert reading.pack_temp_valid is False
    # 25.0 with pack_temp_valid=False is the untouched firmware default,
    # not a real measurement - the caller must check the flag, not infer
    # invalidity from the specific value.
    assert reading.pack_temp_c == 25.0


def test_returns_none_when_stale(tmp_path) -> None:
    _write(
        tmp_path,
        {"timestamp": time.time() - 30, "pack_voltage_v": 12.34, "pack_temp_c": 25.6},
    )

    assert read_latest_telemetry(tmp_path) is None
