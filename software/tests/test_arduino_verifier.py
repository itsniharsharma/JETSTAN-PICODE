"""Tests for software.arduino_updates.verifier."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import VerificationError
from software.arduino_updates.firmware import Firmware
from software.arduino_updates.verifier import verify_flash


def _config() -> ArduinoConfig:
    return ArduinoConfig(
        enabled=True,
        board="uno",
        port="/dev/ttyACM0",
        baud=115200,
        firmware_path=Path("/etc/jetstan/firmware.hex"),
        state_dir=Path("/var/lib/jetstan"),
        flash_retries=3,
        flash_retry_delay_seconds=0,
        flash_timeout_seconds=60,
        verify_timeout_seconds=30,
        avrdude_path="avrdude",
        auto_compile=True,
        firmware_source=Path("/opt/jetstan/sketch"),
        arduino_cli_path="arduino-cli",
        arduino_cli_config_file=Path("/var/lib/jetstan/arduino-cli/arduino-cli.yaml"),
        compile_timeout_seconds=60,
        core_version=None,
        cli_min_version=None,
    )


def _firmware(tmp_path) -> Firmware:
    path = tmp_path / "firmware.hex"
    path.write_bytes(b"content")
    return Firmware.load(path)


def test_verify_flash_logs_success_when_flasher_confirms_match(
    tmp_path, caplog, mocker
) -> None:
    flasher = mocker.Mock()
    flasher.verify.return_value = True

    with caplog.at_level(logging.INFO):
        verify_flash("/dev/ttyACM0", _firmware(tmp_path), _config(), flasher)

    assert "Verification successful" in caplog.text


def test_verify_flash_raises_and_logs_when_flasher_reports_mismatch(
    tmp_path, caplog, mocker
) -> None:
    flasher = mocker.Mock()
    flasher.verify.return_value = False

    with caplog.at_level(logging.ERROR):
        with pytest.raises(VerificationError):
            verify_flash("/dev/ttyACM0", _firmware(tmp_path), _config(), flasher)

    assert "Verification failed" in caplog.text
