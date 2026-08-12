"""Tests for software.deployment.bootstrap.

Every host-facing command (subprocess, shutil.which, grp/os group
lookups) is mocked - none of these tests install real system packages or
depend on the actual host's groups, per this project's own convention
for anything OS-facing (see test_arduino_provisioner.py).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from software.arduino_updates.config import ArduinoConfig
from software.deployment.bootstrap import (
    BootstrapResult,
    ValidationError,
    ValidationResult,
    bootstrap_environment,
    validate_environment,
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


# ---- bootstrap_environment: does things, idempotently ----


def test_bootstrap_creates_the_state_dir_when_missing(tmp_path, mocker) -> None:
    state_dir = tmp_path / "jetstan"
    config = _config(enabled=False, state_dir=state_dir)

    result = bootstrap_environment(config)

    assert state_dir.is_dir()
    assert isinstance(result, BootstrapResult)
    assert "state dir ready" in result.detail


def test_bootstrap_is_a_no_op_on_state_dir_when_already_present(tmp_path) -> None:
    state_dir = tmp_path / "jetstan"
    state_dir.mkdir()
    config = _config(enabled=False, state_dir=state_dir)

    bootstrap_environment(config)  # must not raise on an already-existing dir

    assert state_dir.is_dir()


def test_bootstrap_skips_pyserial_and_toolchain_when_arduino_disabled(tmp_path, mocker) -> None:
    config = _config(enabled=False, state_dir=tmp_path)
    ensure_pyserial = mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")
    ensure_toolchain = mocker.patch("software.arduino_updates.provisioner.ensure_arduino_toolchain")

    bootstrap_environment(config)

    ensure_pyserial.assert_not_called()
    ensure_toolchain.assert_not_called()


def test_bootstrap_installs_pyserial_and_provisions_toolchain_when_enabled(tmp_path, mocker) -> None:
    config = _config(enabled=True, state_dir=tmp_path)
    ensure_pyserial = mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")
    ensure_toolchain = mocker.patch(
        "software.arduino_updates.provisioner.ensure_arduino_toolchain",
        return_value=mocker.Mock(detail="arduino:avr==1.8.6 already installed, avrdude present"),
    )

    result = bootstrap_environment(config)

    ensure_pyserial.assert_called_once_with()
    ensure_toolchain.assert_called_once_with(config)
    assert "arduino:avr==1.8.6" in result.detail


def test_bootstrap_propagates_toolchain_errors(tmp_path, mocker) -> None:
    from software.arduino_updates.exceptions import ToolchainError

    config = _config(enabled=True, state_dir=tmp_path)
    mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")
    mocker.patch(
        "software.arduino_updates.provisioner.ensure_arduino_toolchain",
        side_effect=ToolchainError("avrdude is not installed on this host."),
    )

    with pytest.raises(ToolchainError):
        bootstrap_environment(config)


# ---- validate_environment: checks-only, never installs/repairs ----


@pytest.fixture(autouse=True)
def _no_real_subprocess_by_default(mocker):
    """Safety net: any test that forgets to mock shutil.which for the
    checks it exercises fails loudly (a "not found" verdict) rather than
    silently resolving a real executable on the host running the tests."""
    mocker.patch("software.deployment.bootstrap.shutil.which", return_value=None)


def _mock_arduino_cli_and_avrdude_present(mocker):
    mocker.patch(
        "software.deployment.bootstrap.shutil.which",
        side_effect=lambda name: f"/usr/bin/{name}",
    )


def test_validate_passes_when_arduino_disabled_and_state_dir_writable(tmp_path, mocker) -> None:
    config = _config(enabled=False, state_dir=tmp_path)

    result = validate_environment(config)

    assert isinstance(result, ValidationResult)
    assert "disabled" in result.detail


def test_validate_fails_on_unwritable_state_dir(tmp_path, mocker) -> None:
    state_dir = tmp_path / "does_not_exist"
    config = _config(enabled=False, state_dir=state_dir)

    with pytest.raises(ValidationError, match="not writable"):
        validate_environment(config)


def test_validate_fails_when_pyserial_not_importable(tmp_path, mocker) -> None:
    config = _config(enabled=True, state_dir=tmp_path)
    _mock_arduino_cli_and_avrdude_present(mocker)
    mocker.patch("importlib.util.find_spec", return_value=None)
    mocker.patch(
        "software.deployment.bootstrap._run",
        return_value=_completed(0, stdout=json.dumps({"VersionString": "0.35.3"})),
    )

    with pytest.raises(ValidationError, match="pyserial"):
        validate_environment(config)


def test_validate_fails_when_arduino_cli_missing(tmp_path, mocker) -> None:
    config = _config(enabled=True, state_dir=tmp_path)
    mocker.patch("importlib.util.find_spec", return_value=object())
    mocker.patch("software.deployment.bootstrap.shutil.which", return_value=None)

    with pytest.raises(ValidationError, match="arduino-cli not found"):
        validate_environment(config)


def test_validate_fails_when_required_core_missing(tmp_path, mocker) -> None:
    config = _config(enabled=True, state_dir=tmp_path)
    _mock_arduino_cli_and_avrdude_present(mocker)
    mocker.patch("importlib.util.find_spec", return_value=object())

    def _run(command, cfg):
        if "version" in command:
            return _completed(0, stdout=json.dumps({"VersionString": "0.35.3"}))
        if command[-3:] == ["core", "list", "--format"] or "list" in command:
            return _completed(0, stdout=json.dumps({"platforms": []}))
        return _completed(1)

    mocker.patch("software.deployment.bootstrap._run", side_effect=_run)
    mocker.patch(
        "subprocess.run",
        return_value=_completed(0, stdout="avrdude version 6.3\n", stderr=""),
    )

    with pytest.raises(ValidationError, match="not installed"):
        validate_environment(config)


def test_validate_fails_when_avrdude_binary_does_not_identify_itself(tmp_path, mocker) -> None:
    config = _config(enabled=True, state_dir=tmp_path)
    _mock_arduino_cli_and_avrdude_present(mocker)
    mocker.patch("importlib.util.find_spec", return_value=object())
    mocker.patch(
        "software.deployment.bootstrap._run",
        side_effect=[
            _completed(0, stdout=json.dumps({"VersionString": "0.35.3"})),
            _completed(0, stdout=json.dumps({"platforms": [{"id": "arduino:avr", "installed_version": "1.8.6"}]})),
        ],
    )
    mocker.patch("subprocess.run", return_value=_completed(1, stdout="not the tool you wanted", stderr=""))

    with pytest.raises(ValidationError, match="does not identify itself as avrdude"):
        validate_environment(config)


def test_validate_passes_when_everything_checks_out(tmp_path, mocker) -> None:
    config = _config(enabled=True, state_dir=tmp_path)
    _mock_arduino_cli_and_avrdude_present(mocker)
    mocker.patch("importlib.util.find_spec", return_value=object())
    mocker.patch(
        "software.deployment.bootstrap._run",
        side_effect=[
            _completed(0, stdout=json.dumps({"VersionString": "0.35.3"})),
            _completed(0, stdout=json.dumps({"platforms": [{"id": "arduino:avr", "installed_version": "1.8.6"}]})),
        ],
    )
    mocker.patch("subprocess.run", return_value=_completed(0, stdout="avrdude version 6.3\n", stderr=""))
    mocker.patch("software.deployment.bootstrap._validate_dialout_group")

    result = validate_environment(config)

    assert "Arduino support enabled" in result.detail


# ---- fresh-Pi scenario: nothing present, bootstrap fixes what it can,
# validate then confirms a genuinely clean result ----


def test_fresh_environment_bootstraps_then_validates_cleanly(tmp_path, mocker) -> None:
    """Simulates a brand-new host: no state dir, pyserial not importable,
    Arduino core missing. bootstrap_environment must install/prepare
    everything it can (never touching arduino-cli/avrdude themselves -
    those are the one-time installer's job, see arduino_provision.py),
    and validate_environment must then find a genuinely clean result -
    not because it trusts bootstrap blindly, but because it re-checks
    for real."""
    state_dir = tmp_path / "var_lib_jetstan"  # does not exist yet
    config = _config(enabled=True, state_dir=state_dir)

    ensure_pyserial = mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")
    ensure_toolchain = mocker.patch(
        "software.arduino_updates.provisioner.ensure_arduino_toolchain",
        return_value=mocker.Mock(detail="installed arduino:avr==1.8.6"),
    )

    bootstrap_result = bootstrap_environment(config)

    assert state_dir.is_dir()
    ensure_pyserial.assert_called_once_with()
    ensure_toolchain.assert_called_once_with(config)
    assert "installed arduino:avr==1.8.6" in bootstrap_result.detail

    # Now validate for real, against the state bootstrap actually left
    # behind - only the toolchain/pyserial presence checks are mocked
    # (this sandbox has neither installed), state dir writability is
    # exercised for real against the directory bootstrap just created.
    _mock_arduino_cli_and_avrdude_present(mocker)
    mocker.patch("importlib.util.find_spec", return_value=object())
    mocker.patch(
        "software.deployment.bootstrap._run",
        side_effect=[
            _completed(0, stdout=json.dumps({"VersionString": "0.35.3"})),
            _completed(0, stdout=json.dumps({"platforms": [{"id": "arduino:avr", "installed_version": "1.8.6"}]})),
        ],
    )
    mocker.patch("subprocess.run", return_value=_completed(0, stdout="avrdude version 6.3\n", stderr=""))
    mocker.patch("software.deployment.bootstrap._validate_dialout_group")

    validate_result = validate_environment(config)

    assert "Arduino support enabled" in validate_result.detail


def test_fresh_environment_with_no_network_fails_bootstrap_not_validate(tmp_path, mocker) -> None:
    """If the Arduino core genuinely can't be installed (e.g. no network
    at boot), bootstrap_environment itself must raise - validate_environment
    is never even reached, because pipeline.py's DAG dependency chain
    (bootstrap_environment -> validate_environment -> ...) blocks it, the
    same way any critical=True task failure blocks its dependents. This
    test only proves the first half: bootstrap fails loudly, not silently."""
    from software.arduino_updates.exceptions import ToolchainError

    config = _config(enabled=True, state_dir=tmp_path / "state")
    mocker.patch("software.deployment.dependencies.ensure_pyserial_installed")
    mocker.patch(
        "software.arduino_updates.provisioner.ensure_arduino_toolchain",
        side_effect=ToolchainError(
            "Failed to install Arduino core arduino:avr.\n  Reason: Temporary failure in "
            "name resolution (retried 3x - if this is a network outage, this will succeed "
            "automatically on a later restart once connectivity returns)"
        ),
    )

    with pytest.raises(ToolchainError, match="Temporary failure in name resolution"):
        bootstrap_environment(config)


def test_validate_collects_every_problem_not_just_the_first(tmp_path, mocker) -> None:
    """A human fixing a freshly-provisioned Pi benefits from the full
    list of what's wrong, not one problem at a time across repeated
    restarts."""
    state_dir = tmp_path / "missing"
    config = _config(enabled=True, state_dir=state_dir)
    mocker.patch("software.deployment.bootstrap.shutil.which", return_value=None)
    mocker.patch("importlib.util.find_spec", return_value=None)

    with pytest.raises(ValidationError) as exc_info:
        validate_environment(config)

    message = str(exc_info.value)
    assert "not writable" in message
    assert "pyserial" in message
    assert "arduino-cli not found" in message
