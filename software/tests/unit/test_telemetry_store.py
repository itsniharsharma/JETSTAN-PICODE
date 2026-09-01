"""Unit tests for software.sensors.telemetry_store - pure file reads,
no pyserial dependency (that's the whole point of this module, per its
own docstring). Was previously untested."""

from __future__ import annotations

import json
import time

from software.sensors import telemetry_store
from software.sensors.serial_telemetry import TELEMETRY_FILENAME


def _write_raw(state_dir, payload: dict) -> None:
    (state_dir / TELEMETRY_FILENAME).write_text(json.dumps(payload))


def test_read_latest_telemetry_returns_none_when_absent(tmp_path) -> None:
    assert telemetry_store.read_latest_telemetry(tmp_path) is None


def test_read_latest_telemetry_returns_a_fresh_reading(tmp_path) -> None:
    _write_raw(tmp_path, {
        "timestamp": time.time(), "pack_voltage_v": 378.5, "pack_temp_c": 26.0, "pack_temp_valid": True,
    })

    reading = telemetry_store.read_latest_telemetry(tmp_path)

    assert reading is not None
    assert reading.pack_voltage_v == 378.5
    assert reading.pack_temp_c == 26.0
    assert reading.pack_temp_valid is True


def test_read_latest_telemetry_treats_a_stale_reading_as_unavailable(tmp_path) -> None:
    old_timestamp = time.time() - telemetry_store.STALE_AFTER_SECONDS - 1.0
    _write_raw(tmp_path, {"timestamp": old_timestamp, "pack_voltage_v": 378.0, "pack_temp_c": 26.0})

    assert telemetry_store.read_latest_telemetry(tmp_path) is None


def test_pack_temp_valid_none_when_absent_from_the_payload(tmp_path) -> None:
    """Older firmware builds predate the t_valid field entirely - must
    read back as None (unknown), never silently coerced to True/False."""
    _write_raw(tmp_path, {"timestamp": time.time(), "pack_voltage_v": 378.0, "pack_temp_c": 26.0})

    reading = telemetry_store.read_latest_telemetry(tmp_path)

    assert reading.pack_temp_valid is None


def test_malformed_file_is_treated_as_unavailable(tmp_path) -> None:
    (tmp_path / TELEMETRY_FILENAME).write_text("not json")

    assert telemetry_store.read_latest_telemetry(tmp_path) is None


def test_missing_required_field_is_treated_as_unavailable(tmp_path) -> None:
    _write_raw(tmp_path, {"timestamp": time.time(), "pack_voltage_v": 378.0})  # no pack_temp_c

    assert telemetry_store.read_latest_telemetry(tmp_path) is None
