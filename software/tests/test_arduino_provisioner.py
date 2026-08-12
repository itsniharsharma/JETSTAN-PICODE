"""Tests for software.arduino_updates.provisioner.

Every host-installation command is mocked (subprocess.run) - none of
these tests install real system packages, per the project's own
convention for anything OS-facing.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import ToolchainError, UnsupportedBoardError
from software.arduino_updates.provisioner import (
    ArduinoAVRProvisioner,
    ProvisionResult,
    _platform_id,
    _version_tuple,
    ensure_arduino_toolchain,
    get_provisioner,
)


def _config(**overrides) -> ArduinoConfig:
    values = dict(
        enabled=True,
        board="uno",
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
    values.update(overrides)
    return ArduinoConfig(**values)


def _completed(returncode=0, stdout="", stderr="") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _core_list(platform="arduino:avr", version="1.8.6") -> subprocess.CompletedProcess:
    return _completed(0, stdout=json.dumps({"platforms": [{"id": platform, "installed_version": version}]}))


def _empty_core_list() -> subprocess.CompletedProcess:
    return _completed(0, stdout=json.dumps({"platforms": []}))


def _cli_version(version="0.35.3") -> subprocess.CompletedProcess:
    return _completed(0, stdout=json.dumps({"VersionString": version}))


@pytest.fixture(autouse=True)
def _tools_on_path(mocker):
    mocker.patch(
        "software.arduino_updates.provisioner.shutil.which",
        side_effect=lambda name: f"/usr/bin/{name}",
    )


# ---- 1/7: both tools present ----


def test_ensure_ready_succeeds_when_everything_already_installed(mocker) -> None:
    config = _config()
    run = mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run", return_value=_core_list()
    )

    result = ArduinoAVRProvisioner().ensure_ready(config)

    assert result == ProvisionResult(
        action="already_ready", detail="arduino:avr==1.8.6 already installed, avrdude present"
    )
    run.assert_called_once()  # only "core list" - no install, no update-index


# ---- 2: arduino-cli missing ----


def test_ensure_ready_raises_when_arduino_cli_missing(mocker) -> None:
    mocker.patch("software.arduino_updates.provisioner.shutil.which", return_value=None)
    config = _config()

    with pytest.raises(ToolchainError, match="arduino-cli is not installed"):
        ArduinoAVRProvisioner().ensure_ready(config)


def test_arduino_cli_missing_error_explains_root_is_required(mocker) -> None:
    mocker.patch("software.arduino_updates.provisioner.shutil.which", return_value=None)
    config = _config()

    with pytest.raises(ToolchainError, match="root-level host provisioning"):
        ArduinoAVRProvisioner().ensure_ready(config)


# ---- 8: avrdude missing ----


def test_ensure_ready_raises_when_avrdude_missing(mocker) -> None:
    mocker.patch(
        "software.arduino_updates.provisioner.shutil.which",
        side_effect=lambda name: "/usr/bin/arduino-cli" if name == "arduino-cli" else None,
    )
    config = _config()

    with pytest.raises(ToolchainError, match="avrdude is not installed"):
        ArduinoAVRProvisioner().ensure_ready(config)


# ---- 3/4: arduino-cli version ----


def test_ensure_ready_passes_when_cli_version_meets_minimum(mocker) -> None:
    config = _config(cli_min_version="0.30.0")
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        side_effect=[_cli_version("0.35.3"), _core_list()],
    )

    result = ArduinoAVRProvisioner().ensure_ready(config)

    assert result.action == "already_ready"


def test_ensure_ready_raises_when_cli_version_below_minimum(mocker) -> None:
    config = _config(cli_min_version="1.0.0")
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        return_value=_cli_version("0.35.3"),
    )

    with pytest.raises(ToolchainError, match="does not meet the required minimum"):
        ArduinoAVRProvisioner().ensure_ready(config)


def test_cli_version_check_is_skipped_when_no_minimum_configured(mocker) -> None:
    config = _config(cli_min_version=None)
    run = mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run", return_value=_core_list()
    )

    ArduinoAVRProvisioner().ensure_ready(config)

    # Only "core list" - no "version" subcommand ever invoked.
    run.assert_called_once()
    assert run.call_args.args[0][-3:] == ["core", "list", "--format"] or "version" not in " ".join(
        run.call_args.args[0]
    )


# ---- 5/6: core already installed vs missing ----


def test_ensure_ready_treats_matching_core_version_as_ready(mocker) -> None:
    config = _config(core_version="1.8.6")
    run = mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run", return_value=_core_list(version="1.8.6")
    )

    result = ArduinoAVRProvisioner().ensure_ready(config)

    assert result.action == "already_ready"
    run.assert_called_once()  # no install attempted


def test_ensure_ready_installs_when_core_is_missing(mocker) -> None:
    config = _config()
    run = mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        side_effect=[_empty_core_list(), _completed(0), _completed(0), _core_list()],
    )

    result = ArduinoAVRProvisioner().ensure_ready(config)

    assert result == ProvisionResult(action="installed_core", detail="installed arduino:avr==1.8.6")
    commands = [call.args[0] for call in run.call_args_list]
    assert any(cmd[-2:] == ["core", "update-index"] or "update-index" in cmd for cmd in commands)
    assert any("install" in cmd for cmd in commands)


def test_ensure_ready_upgrades_when_core_version_mismatched(mocker) -> None:
    config = _config(core_version="1.9.0")
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        side_effect=[_core_list(version="1.8.6"), _completed(0), _completed(0), _core_list(version="1.9.0")],
    )

    result = ArduinoAVRProvisioner().ensure_ready(config)

    assert result.action == "installed_core"
    assert result.detail == "installed arduino:avr==1.9.0"


# ---- 9/10: provisioning succeeds / fails ----


def test_ensure_ready_raises_with_clear_reason_when_core_install_fails(mocker) -> None:
    """Network-dependent calls (update-index, install) are bounded-retried
    (see _NETWORK_RETRY_ATTEMPTS) - a persistent failure exhausts all
    attempts before raising, never retries forever."""
    from software.arduino_updates.provisioner import _NETWORK_RETRY_ATTEMPTS

    config = _config()
    mocker.patch("software.arduino_updates.provisioner.time.sleep")
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        side_effect=[_empty_core_list(), _completed(0)]
        + [_completed(1, stderr="network unreachable")] * _NETWORK_RETRY_ATTEMPTS,
    )

    with pytest.raises(ToolchainError) as exc_info:
        ArduinoAVRProvisioner().ensure_ready(config)

    message = str(exc_info.value)
    assert "Failed to install Arduino core arduino:avr" in message
    assert "network unreachable" in message
    assert str(config.arduino_cli_config_file.parent) in message
    assert f"retried {_NETWORK_RETRY_ATTEMPTS}x" in message


def test_ensure_ready_recovers_after_a_transient_network_failure(mocker) -> None:
    """The whole point of retrying: a install that fails once (e.g. a
    momentary DNS blip) and then succeeds on a later attempt must not be
    treated as a hard failure."""
    config = _config()
    mocker.patch("software.arduino_updates.provisioner.time.sleep")
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        side_effect=[
            _empty_core_list(),
            _completed(0),  # update-index: succeeds first try
            _completed(1, stderr="temporary failure resolving downloads.arduino.cc"),
            _completed(0),  # install: succeeds on 2nd attempt
            _core_list(),
        ],
    )

    result = ArduinoAVRProvisioner().ensure_ready(config)

    assert result.action == "installed_core"


def test_ensure_ready_raises_when_install_reports_success_but_core_still_missing(mocker) -> None:
    """arduino-cli exited 0, but a re-check still can't find the core -
    must not be trusted as success just because the exit code was clean."""
    config = _config()
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run",
        side_effect=[_empty_core_list(), _completed(0), _completed(0), _empty_core_list()],
    )

    with pytest.raises(ToolchainError, match="still isn't confirmed installed"):
        ArduinoAVRProvisioner().ensure_ready(config)


# ---- 13/14: idempotency / no unnecessary reinstall ----


def test_calling_ensure_ready_twice_when_already_correct_never_reinstalls(mocker) -> None:
    config = _config()
    run = mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run", return_value=_core_list()
    )

    first = ArduinoAVRProvisioner().ensure_ready(config)
    second = ArduinoAVRProvisioner().ensure_ready(config)

    assert first.action == second.action == "already_ready"
    assert run.call_count == 2  # one "core list" per call, never an install
    for call in run.call_args_list:
        assert "install" not in call.args[0]


# ---- 15: no secrets logged ----


def test_ensure_ready_never_logs_anything_credential_shaped(mocker, caplog) -> None:
    import logging

    config = _config()
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run", return_value=_core_list()
    )

    with caplog.at_level(logging.DEBUG):
        ArduinoAVRProvisioner().ensure_ready(config)

    lowered = caplog.text.lower()
    for forbidden in ("password", "mqtt", "token", "secret"):
        assert forbidden not in lowered


# ---- registry / helpers ----


def test_get_provisioner_returns_avr_provisioner() -> None:
    assert isinstance(get_provisioner("avr"), ArduinoAVRProvisioner)


def test_get_provisioner_raises_for_unknown_family() -> None:
    with pytest.raises(UnsupportedBoardError):
        get_provisioner("stm32")


def test_ensure_arduino_toolchain_dispatches_via_board_profile(mocker) -> None:
    config = _config(board="mega2560")
    mocker.patch(
        "software.arduino_updates.provisioner.subprocess.run", return_value=_core_list()
    )

    result = ensure_arduino_toolchain(config)

    assert result.action == "already_ready"


def test_platform_id_extracts_first_two_fqbn_segments() -> None:
    assert _platform_id("arduino:avr:uno") == "arduino:avr"
    assert _platform_id("arduino:avr:mega") == "arduino:avr"


@pytest.mark.parametrize(
    ("version", "expected"),
    [("0.35.3", (0, 35, 3)), ("1.8.6", (1, 8, 6)), ("2.0", (2, 0, 0)), ("1.2.3-rc1", (1, 2, 3))],
)
def test_version_tuple_parses_common_forms(version, expected) -> None:
    assert _version_tuple(version) == expected


def test_version_tuple_orders_correctly_for_comparison() -> None:
    assert _version_tuple("0.9.0") < _version_tuple("0.10.0")
    assert _version_tuple("1.0.0") > _version_tuple("0.35.3")
