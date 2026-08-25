"""Tests for software.arduino_updates.config."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from software.arduino_updates.config import ArduinoConfig, _BOARD_PROFILES
from software.arduino_updates.exceptions import UnsupportedBoardError


def _clear_arduino_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ARDUINO_ENABLED",
        "ARDUINO_BOARD",
        "ARDUINO_PORT",
        "ARDUINO_BAUD",
        "ARDUINO_FIRMWARE_PATH",
        "ARDUINO_STATE_DIR",
        "ARDUINO_FLASH_RETRIES",
        "ARDUINO_FLASH_RETRY_DELAY_SECONDS",
        "ARDUINO_FLASH_TIMEOUT_SECONDS",
        "ARDUINO_VERIFY_TIMEOUT_SECONDS",
        "ARDUINO_AVRDUDE_PATH",
        "ARDUINO_AUTO_COMPILE",
        "ARDUINO_FIRMWARE_SOURCE",
        "ARDUINO_CLI_PATH",
        "ARDUINO_COMPILE_TIMEOUT_SECONDS",
        "ARDUINO_CLI_CONFIG_FILE",
        "ARDUINO_CORE_VERSION",
        "ARDUINO_CLI_MIN_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)


def test_from_env_defaults_to_disabled_with_sane_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)

    config = ArduinoConfig.from_env()

    assert config.enabled is False
    assert config.board == "uno"
    assert config.port == "auto"
    assert config.baud == 115200
    assert config.state_dir == Path("/var/lib/jetstan")
    assert config.flash_retries == 3
    assert config.flash_retry_delay_seconds == 3
    # Default firmware_path lives under state_dir (always writable by the
    # unprivileged service), not /etc/jetstan (root-owned, holds secrets).
    assert config.firmware_path == Path("/var/lib/jetstan/firmware.hex")
    assert config.auto_compile is True
    assert config.arduino_cli_path == "arduino-cli"
    assert config.compile_timeout_seconds == 60
    # Explicit config file under state_dir - never $HOME-derived, since
    # the jetstan service account has no home directory.
    assert config.arduino_cli_config_file == Path(
        "/var/lib/jetstan/arduino-cli/arduino-cli.yaml"
    )
    # Packaged sample sketch, resolved without needing SKETCH_DIR gymnastics.
    assert config.firmware_source.name == "motor_test"
    assert config.firmware_source.is_dir()
    # No tested-against version has ever been recorded anywhere in this
    # repository - unset by default rather than an invented pin.
    assert config.core_version is None
    assert config.cli_min_version is None


def test_core_version_and_cli_min_version_are_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_CORE_VERSION", "1.8.6")
    monkeypatch.setenv("ARDUINO_CLI_MIN_VERSION", "0.35.0")

    config = ArduinoConfig.from_env()

    assert config.core_version == "1.8.6"
    assert config.cli_min_version == "0.35.0"


def test_firmware_path_default_follows_custom_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_STATE_DIR", "/custom/state")

    config = ArduinoConfig.from_env()

    assert config.firmware_path == Path("/custom/state/firmware.hex")


def test_arduino_cli_config_file_default_follows_custom_state_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_STATE_DIR", "/custom/state")

    config = ArduinoConfig.from_env()

    assert config.arduino_cli_config_file == Path("/custom/state/arduino-cli/arduino-cli.yaml")


def test_arduino_cli_config_file_explicit_override(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_CLI_CONFIG_FILE", "/opt/custom/arduino-cli.yaml")

    config = ArduinoConfig.from_env()

    assert config.arduino_cli_config_file == Path("/opt/custom/arduino-cli.yaml")


def test_firmware_path_explicit_override_wins_over_state_dir_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_FIRMWARE_PATH", "/etc/jetstan/firmware.hex")

    config = ArduinoConfig.from_env()

    assert config.firmware_path == Path("/etc/jetstan/firmware.hex")


def test_auto_compile_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_AUTO_COMPILE", "false")

    assert ArduinoConfig.from_env().auto_compile is False


def test_flash_retry_delay_seconds_is_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_FLASH_RETRY_DELAY_SECONDS", "10")

    assert ArduinoConfig.from_env().flash_retry_delay_seconds == 10


# --- regression test: a standalone `jetstan-ev` invocation (not started
# by systemd) must see the same production config the systemd-launched
# agent gets for free via EnvironmentFile= ---


def test_from_env_picks_up_values_from_the_production_env_file(
    tmp_path, mocker, monkeypatch
) -> None:
    _clear_arduino_env(monkeypatch)
    prod_file = tmp_path / "agent.env"
    prod_file.write_text(
        "ARDUINO_ENABLED=true\n"
        "ARDUINO_BOARD=uno\n"
        "ARDUINO_PORT=auto\n"
        "ARDUINO_BAUD=115200\n"
    )
    mocker.patch("software._dotenv.PRODUCTION_ENV_FILE", prod_file)
    mocker.patch("software._dotenv._LOCAL_ENV_FILE", tmp_path / "does-not-exist.env")

    try:
        from software._dotenv import load_config_env

        load_config_env()
        config = ArduinoConfig.from_env()

        assert config.enabled is True
        assert config.board == "uno"
        assert config.port == "auto"
        assert config.baud == 115200
    finally:
        # load_dotenv() writes os.environ directly - monkeypatch does not
        # track/auto-revert that, so these must be cleaned up explicitly
        # to avoid leaking into later tests in the same session.
        for name in ("ARDUINO_ENABLED", "ARDUINO_BOARD", "ARDUINO_PORT", "ARDUINO_BAUD"):
            os.environ.pop(name, None)


def test_from_env_reads_explicit_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_ENABLED", "true")
    monkeypatch.setenv("ARDUINO_BOARD", "MEGA2560")
    monkeypatch.setenv("ARDUINO_PORT", "/dev/ttyACM0")
    monkeypatch.setenv("ARDUINO_BAUD", "57600")

    config = ArduinoConfig.from_env()

    assert config.enabled is True
    assert config.board == "mega2560"
    assert config.port == "/dev/ttyACM0"
    assert config.baud == 57600


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on"])
def test_parse_bool_accepts_common_truthy_spellings(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_ENABLED", value)

    assert ArduinoConfig.from_env().enabled is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off", ""])
def test_parse_bool_treats_anything_else_as_false(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_ENABLED", value)

    assert ArduinoConfig.from_env().enabled is False


def test_board_profile_resolves_known_board(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_BOARD", "uno")

    profile = ArduinoConfig.from_env().board_profile

    assert profile.mcu == "atmega328p"
    assert profile.family == "avr"


def test_board_profile_raises_for_unknown_board(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_arduino_env(monkeypatch)
    monkeypatch.setenv("ARDUINO_BOARD", "esp32")

    with pytest.raises(UnsupportedBoardError):
        ArduinoConfig.from_env().board_profile


def test_every_registered_board_profile_is_resolvable() -> None:
    for name in _BOARD_PROFILES:
        config = ArduinoConfig(
            enabled=True,
            board=name,
            port="auto",
            baud=115200,
            firmware_path=Path("/var/lib/jetstan/firmware.hex"),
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
        assert config.board_profile.mcu
        assert config.board_profile.fqbn.startswith("arduino:avr:")
