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


def test_returns_none_when_stale(tmp_path) -> None:
    _write(
        tmp_path,
        {"timestamp": time.time() - 30, "pack_voltage_v": 12.34, "pack_temp_c": 25.6},
    )

    assert read_latest_telemetry(tmp_path) is None
