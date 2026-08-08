"""Tests for cloud_logics.provisioning.serial."""

from __future__ import annotations

from cloud_logics.provisioning.serial import format_serial


def test_format_serial_zero_pads_to_six_digits() -> None:
    assert format_serial("pilot-a", 1) == "pilot-a-000001"


def test_format_serial_handles_large_numbers() -> None:
    assert format_serial("pilot-a", 123456) == "pilot-a-123456"
