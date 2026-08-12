"""Tests for software.arduino_updates.flasher."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import (
    ArduinoPermissionError,
    FlashError,
    FlashTimeoutError,
    UnsupportedBoardError,
)
from software.arduino_updates.firmware import Firmware
from software.arduino_updates.flasher import AVRDudeFlasher, get_flasher


def _config(**overrides) -> ArduinoConfig:
    values = dict(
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
    values.update(overrides)
    return ArduinoConfig(**values)


def _firmware(tmp_path) -> Firmware:
    path = tmp_path / "firmware.hex"
    path.write_bytes(b"content")
    return Firmware.load(path)


def _completed(returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


@pytest.fixture(autouse=True)
def _avrdude_on_path(mocker):
    mocker.patch("software.arduino_updates.flasher.shutil.which", return_value="/usr/bin/avrdude")


@pytest.fixture(autouse=True)
def _no_real_sleep(mocker):
    # flash_retry_delay_seconds=0 in _config() already makes this a no-op
    # in practice, but patching time.sleep too means any test that
    # overrides the delay still can't actually slow the suite down.
    return mocker.patch("software.arduino_updates.flasher.time.sleep")


def test_flash_succeeds_on_first_attempt(mocker, tmp_path) -> None:
    run = mocker.patch(
        "software.arduino_updates.flasher.subprocess.run", return_value=_completed(0)
    )

    result = AVRDudeFlasher().flash("/dev/ttyACM0", _firmware(tmp_path), _config())

    assert result.success is True
    assert result.attempts == 1
    run.assert_called_once()
    command = run.call_args.args[0]
    assert command[0] == "/usr/bin/avrdude"
    assert "-P" in command and "/dev/ttyACM0" in command
    assert any(arg.startswith("flash:w:") for arg in command)


def test_flash_retries_then_succeeds(mocker, tmp_path) -> None:
    run = mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        side_effect=[_completed(1, "sync error"), _completed(1, "sync error"), _completed(0)],
    )

    result = AVRDudeFlasher().flash("/dev/ttyACM0", _firmware(tmp_path), _config())

    assert result.success is True
    assert result.attempts == 3
    assert run.call_count == 3


def test_flash_paces_retries_with_configured_delay(mocker, tmp_path) -> None:
    """A failed/interrupted write can leave the board needing a moment to
    recover - retrying instantly doesn't give it that. No sleep after
    the final attempt: nothing left to wait for once it's over."""
    sleep = mocker.patch("software.arduino_updates.flasher.time.sleep")
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        side_effect=[_completed(1, "sync error"), _completed(1, "sync error"), _completed(0)],
    )

    AVRDudeFlasher().flash(
        "/dev/ttyACM0", _firmware(tmp_path), _config(flash_retry_delay_seconds=3)
    )

    assert sleep.call_count == 2  # between attempts 1->2 and 2->3, not after the last
    sleep.assert_called_with(3)


def test_flash_exhausts_retries_and_raises_flash_error(mocker, tmp_path) -> None:
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        return_value=_completed(1, "avrdude: stk500_recv(): programmer is not responding"),
    )

    with pytest.raises(FlashError):
        AVRDudeFlasher().flash("/dev/ttyACM0", _firmware(tmp_path), _config(flash_retries=3))


def test_flash_permission_denied_raises_immediately_without_exhausting_retries(
    mocker, tmp_path
) -> None:
    run = mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        return_value=_completed(1, "avrdude: ser_open(): can't open device: Permission denied"),
    )

    with pytest.raises(ArduinoPermissionError):
        AVRDudeFlasher().flash("/dev/ttyACM0", _firmware(tmp_path), _config(flash_retries=5))

    assert run.call_count == 1


def test_flash_timeout_on_final_attempt_raises_flash_timeout_error(mocker, tmp_path) -> None:
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="avrdude", timeout=60),
    )

    with pytest.raises(FlashTimeoutError):
        AVRDudeFlasher().flash("/dev/ttyACM0", _firmware(tmp_path), _config(flash_retries=2))


def test_verify_returns_true_on_match(mocker, tmp_path) -> None:
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run", return_value=_completed(0)
    )

    assert AVRDudeFlasher().verify("/dev/ttyACM0", _firmware(tmp_path), _config()) is True


def test_verify_returns_false_on_mismatch(mocker, tmp_path) -> None:
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        return_value=_completed(1, "avrdude: verification error, content mismatch"),
    )

    assert AVRDudeFlasher().verify("/dev/ttyACM0", _firmware(tmp_path), _config()) is False


def test_verify_raises_on_permission_denied(mocker, tmp_path) -> None:
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        return_value=_completed(1, "Permission denied"),
    )

    with pytest.raises(ArduinoPermissionError):
        AVRDudeFlasher().verify("/dev/ttyACM0", _firmware(tmp_path), _config())


def test_verify_raises_flash_timeout_error_on_timeout(mocker, tmp_path) -> None:
    mocker.patch(
        "software.arduino_updates.flasher.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="avrdude", timeout=30),
    )

    with pytest.raises(FlashTimeoutError):
        AVRDudeFlasher().verify("/dev/ttyACM0", _firmware(tmp_path), _config())


def test_flash_raises_flash_error_when_avrdude_not_installed(mocker, tmp_path) -> None:
    mocker.patch("software.arduino_updates.flasher.shutil.which", return_value=None)

    with pytest.raises(FlashError, match="avrdude"):
        AVRDudeFlasher().flash("/dev/ttyACM0", _firmware(tmp_path), _config())


def test_get_flasher_returns_registered_family() -> None:
    assert get_flasher("avr") is get_flasher("avr")


def test_get_flasher_raises_for_unknown_family() -> None:
    with pytest.raises(UnsupportedBoardError):
        get_flasher("stm32")
