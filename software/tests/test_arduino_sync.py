"""Tests for software.arduino_updates.check_and_flash / sync_firmware_safe."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from software.arduino_updates import ArduinoSyncResult, check_and_flash, sync_firmware_safe
from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import BoardNotFoundError, FlashError


def _config(tmp_path, **overrides) -> ArduinoConfig:
    values = dict(
        enabled=True,
        board="uno",
        port="auto",
        baud=115200,
        firmware_path=tmp_path / "firmware.hex",
        state_dir=tmp_path / "state",
        flash_retries=3,
        flash_retry_delay_seconds=0,
        flash_timeout_seconds=60,
        verify_timeout_seconds=30,
        avrdude_path="avrdude",
        auto_compile=True,
        firmware_source=tmp_path / "sketch",
        arduino_cli_path="arduino-cli",
        arduino_cli_config_file=tmp_path / "state" / "arduino-cli" / "arduino-cli.yaml",
        compile_timeout_seconds=60,
        core_version=None,
        cli_min_version=None,
    )
    values.update(overrides)
    return ArduinoConfig(**values)


def test_disabled_config_is_a_no_op(tmp_path) -> None:
    config = _config(tmp_path, enabled=False)

    result = check_and_flash(config)

    assert result == ArduinoSyncResult(attempted=False, flashed=False, detail="disabled")


def test_missing_firmware_file_is_a_no_op(tmp_path, caplog) -> None:
    config = _config(tmp_path)  # firmware_path deliberately never written

    with caplog.at_level(logging.INFO):
        result = check_and_flash(config)

    assert result.attempted is False
    assert result.flashed is False
    assert "No Arduino firmware found" in caplog.text


def test_unchanged_firmware_skips_flash_only_after_board_confirms_it(tmp_path, mocker) -> None:
    """A persisted 'already flashed' fingerprint is only trustworthy if
    the real board still agrees - the board could have been swapped or
    reflashed out-of-band since. This must re-verify, not skip blindly."""
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")

    from software.arduino_updates.firmware import Firmware, FirmwareStateStore

    fingerprint = Firmware.load(config.firmware_path).fingerprint
    FirmwareStateStore(config.state_dir).write(fingerprint)

    resolve_port = mocker.patch(
        "software.arduino_updates.resolve_port", return_value="/dev/ttyACM0"
    )
    flasher = mocker.Mock()
    flasher.verify.return_value = True
    mocker.patch("software.arduino_updates.get_flasher", return_value=flasher)

    result = check_and_flash(config)

    assert result.attempted is False
    assert result.flashed is False
    assert "verified" in result.detail
    resolve_port.assert_called_once()
    flasher.verify.assert_called_once()
    flasher.flash.assert_not_called()


def test_unchanged_fingerprint_still_reflashes_if_the_board_disagrees(tmp_path, mocker) -> None:
    """The regression this guards against: persisted state saying
    'already flashed' must never be trusted over the board's actual,
    current contents - a mismatch must trigger a real re-flash, not a
    false 'up to date'."""
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")

    from software.arduino_updates.firmware import Firmware, FirmwareStateStore

    fingerprint = Firmware.load(config.firmware_path).fingerprint
    FirmwareStateStore(config.state_dir).write(fingerprint)

    mocker.patch("software.arduino_updates.resolve_port", return_value="/dev/ttyACM0")
    flasher = mocker.Mock()
    # First call: the pre-flight check - board disagrees with persisted
    # state. Second call: post-flash verification, after the real
    # re-flash this disagreement triggers - that one succeeds.
    flasher.verify.side_effect = [False, True]
    mocker.patch("software.arduino_updates.get_flasher", return_value=flasher)

    result = check_and_flash(config)

    assert result.attempted is True
    assert result.flashed is True
    flasher.flash.assert_called_once()
    assert flasher.verify.call_count == 2


def test_no_board_connected_fails_even_when_fingerprint_is_unchanged(tmp_path, mocker) -> None:
    """Never report success without ever having confirmed a board is
    present - a disconnected Arduino must fail deployment outright, on
    both the "needs flash" and "already up to date" paths alike."""
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")

    from software.arduino_updates.firmware import Firmware, FirmwareStateStore

    fingerprint = Firmware.load(config.firmware_path).fingerprint
    FirmwareStateStore(config.state_dir).write(fingerprint)

    mocker.patch(
        "software.arduino_updates.resolve_port", side_effect=BoardNotFoundError("no board")
    )

    with pytest.raises(BoardNotFoundError):
        check_and_flash(config)


def test_changed_firmware_flashes_verifies_and_persists_state(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")

    mocker.patch("software.arduino_updates.resolve_port", return_value="/dev/ttyACM0")
    flasher = mocker.Mock()
    flasher.verify.return_value = True
    mocker.patch("software.arduino_updates.get_flasher", return_value=flasher)

    result = check_and_flash(config)

    assert result.attempted is True
    assert result.flashed is True
    flasher.flash.assert_called_once()
    flasher.verify.assert_called_once()

    from software.arduino_updates.firmware import Firmware, FirmwareStateStore

    expected_fingerprint = Firmware.load(config.firmware_path).fingerprint
    assert FirmwareStateStore(config.state_dir).read() == expected_fingerprint


def test_check_and_flash_logs_resolved_configuration(tmp_path, mocker, caplog) -> None:
    """None of these are credentials (MQTT auth is a separate config
    class) - safe, and useful, to log in full."""
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")
    mocker.patch("software.arduino_updates.resolve_port", return_value="/dev/ttyACM0")
    flasher = mocker.Mock()
    flasher.verify.return_value = True
    mocker.patch("software.arduino_updates.get_flasher", return_value=flasher)

    with caplog.at_level(logging.INFO):
        check_and_flash(config)

    assert "board=uno" in caplog.text
    assert str(config.firmware_path) in caplog.text


def test_check_and_flash_propagates_errors(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")
    mocker.patch(
        "software.arduino_updates.resolve_port", side_effect=BoardNotFoundError("no board")
    )

    with pytest.raises(BoardNotFoundError):
        check_and_flash(config)


def test_sync_firmware_safe_never_raises_and_logs_failure(tmp_path, mocker, caplog) -> None:
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")
    mocker.patch(
        "software.arduino_updates.resolve_port", side_effect=BoardNotFoundError("no board")
    )

    with caplog.at_level(logging.ERROR):
        result = sync_firmware_safe(config)

    assert result.flashed is False
    assert "Arduino firmware update failed" in caplog.text


def test_sync_firmware_safe_returns_success_result_on_success(tmp_path, mocker) -> None:
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")
    mocker.patch("software.arduino_updates.resolve_port", return_value="/dev/ttyACM0")
    flasher = mocker.Mock()
    flasher.verify.return_value = True
    mocker.patch("software.arduino_updates.get_flasher", return_value=flasher)

    result = sync_firmware_safe(config)

    assert result.flashed is True


def test_sync_firmware_safe_also_swallows_unexpected_non_arduino_errors(
    tmp_path, mocker, caplog
) -> None:
    """A bug here must never take the whole agent down - see the docstring
    in sync_firmware_safe for why this catches more than ArduinoUpdateError."""
    config = _config(tmp_path)
    config.firmware_path.write_bytes(b"content")
    mocker.patch(
        "software.arduino_updates.resolve_port", side_effect=RuntimeError("unexpected bug")
    )

    with caplog.at_level(logging.ERROR):
        result = sync_firmware_safe(config)

    assert result.flashed is False
    assert "unexpectedly" in caplog.text
