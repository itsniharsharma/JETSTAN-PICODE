"""Tests for jetstan_agent.installer.

Every OS-level call (subprocess, chown, pwd/grp lookups, root check) is
mocked -- this dev environment has no real systemd/useradd/root to test
against. Path constants are redirected under tmp_path so the parts of
the installer that really do touch the filesystem (mkdir, atomic writes)
exercise real, portable file I/O instead of hardcoded /etc, /opt paths.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from jetstan_agent import installer


def _completed(command: list[str], returncode: int = 0, stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=command, returncode=returncode, stdout=stdout, stderr="")


@pytest.fixture
def rig(tmp_path, mocker):
    """Patch every OS-facing call and redirect installer paths under tmp_path.

    ``_user_exists``/``_group_exists`` are mocked at the function boundary
    rather than patching the underlying ``pwd``/``grp`` modules directly:
    those modules are POSIX-only and don't exist on this (Windows) dev
    machine, so there's nothing to patch attributes on.
    """
    mocker.patch.object(installer, "OPT_DIR", tmp_path / "opt" / "jetstan")
    mocker.patch.object(installer, "VENV_DIR", tmp_path / "opt" / "jetstan" / "venv")
    mocker.patch.object(installer, "SUPERVISOR_PATH", tmp_path / "opt" / "jetstan" / "supervisor.py")
    mocker.patch.object(installer, "ETC_DIR", tmp_path / "etc" / "jetstan")
    mocker.patch.object(installer, "ENV_FILE", tmp_path / "etc" / "jetstan" / "agent.env")
    mocker.patch.object(installer, "UNIT_PATH", tmp_path / "systemd" / "jetstan-agent.service")
    (tmp_path / "systemd").mkdir()

    mocker.patch.object(installer.system_checks, "is_root", return_value=True)
    mocker.patch.object(installer.system_checks, "has_systemd", return_value=True)
    mocker.patch.object(installer.system_checks, "os_release_pretty_name", return_value="Test OS")
    mocker.patch.object(installer.system_checks, "architecture", return_value="aarch64")
    mocker.patch.object(installer, "current_version", return_value="1.0.0")

    mocker.patch.object(installer.shutil, "chown")
    mocker.patch.object(installer.time, "sleep")

    # avrdude/arduino-cli provisioning touches apt/the network - mocked
    # to a no-op success by default; test_installer_arduino_toolchain.py
    # (via direct calls to _ensure_arduino_toolchain) covers its actual
    # behavior, including failure handling.
    mocker.patch.object(installer.arduino_provision, "ensure_avrdude_installed")
    mocker.patch.object(installer.arduino_provision, "ensure_arduino_cli_installed")

    # No pre-existing system account, by default.
    user_exists = mocker.patch.object(installer, "_user_exists", return_value=False)
    group_exists = mocker.patch.object(installer, "_group_exists", return_value=False)

    run_calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        run_calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            return _completed(command, stdout="active\n")
        return _completed(command)

    mocker.patch.object(installer.subprocess, "run", side_effect=fake_run)

    return SimpleNamespace(run_calls=run_calls, user_exists=user_exists, group_exists=group_exists)


def test_fresh_install_creates_account_venv_config_and_unit(rig) -> None:
    result = installer.main([])

    assert result == 0
    assert any(cmd[:1] == ["groupadd"] for cmd in rig.run_calls)
    assert any(cmd[:1] == ["useradd"] for cmd in rig.run_calls)
    assert any("venv" in cmd for cmd in rig.run_calls)
    assert any(cmd[:2] == ["systemctl", "enable"] for cmd in rig.run_calls)
    assert installer.ENV_FILE.exists()
    assert installer.UNIT_PATH.exists()
    assert "ExecStart=" in installer.UNIT_PATH.read_text()


def test_fresh_install_writes_supervisor_and_points_exec_start_at_it(rig) -> None:
    """The rollback supervisor (see supervisor.py's own docstring for why
    it must be a separate, never-upgraded file) has to actually be
    written and actually be what the unit launches - not just present
    alongside an ExecStart= that still points at the old target."""
    installer.main([])

    assert installer.SUPERVISOR_PATH.exists()
    assert "def decide_and_run" in installer.SUPERVISOR_PATH.read_text()
    assert str(installer.SUPERVISOR_PATH) in installer.UNIT_PATH.read_text()


def test_supervisor_is_resynced_on_every_install_run(rig) -> None:
    """Unlike agent.env (user config, never overwritten), the supervisor
    is project infrastructure - always rewritten so a reinstall always
    syncs it to whatever this installed version ships."""
    installer.SUPERVISOR_PATH.parent.mkdir(parents=True, exist_ok=True)
    installer.SUPERVISOR_PATH.write_text("# stale placeholder from an older version\n")

    installer.main([])

    assert "def decide_and_run" in installer.SUPERVISOR_PATH.read_text()


def test_dialout_group_membership_granted_when_group_exists(rig) -> None:
    rig.group_exists.return_value = True

    installer.main([])

    assert any(
        cmd == ["usermod", "-aG", "dialout", "jetstan"] for cmd in rig.run_calls
    )


def test_dialout_group_membership_skipped_when_group_absent(rig) -> None:
    rig.group_exists.return_value = False

    installer.main([])

    assert not any(cmd[:1] == ["usermod"] for cmd in rig.run_calls)


def test_fresh_install_installs_vehicle_software_into_the_same_venv(rig) -> None:
    """The regression this guards against: message_router.py's
    CUSTOM_HANDLERS mechanism imports `software.handlers` in-process, so
    a Pi that never had jetstan_ev_software installed reports every
    application command (including software.available) as "Unknown
    command type" - not because jetstan-agent is stale, but because this
    package was never present at all."""
    installer.main([])

    assert any(
        cmd[:5] == [str(installer._venv_python()), "-m", "pip", "install", "--no-input"]
        and cmd[-1] == "jetstan_ev_software"
        for cmd in rig.run_calls
    )


def test_vehicle_software_install_failure_does_not_fail_the_whole_install(rig, caplog) -> None:
    """Best-effort, same as _ensure_dialout_group_membership: a missing
    or not-yet-published release must not block jetstan-agent itself
    from installing and running."""
    real_fake_run = installer.subprocess.run.side_effect

    def failing_fake_run(command, **kwargs):
        if command[-1] == "jetstan_ev_software":
            return _completed(command, returncode=1, stdout="")
        return real_fake_run(command, **kwargs)

    installer.subprocess.run.side_effect = failing_fake_run

    result = installer.main([])

    assert result == 0
    assert "Could not install jetstan_ev_software" in caplog.text


def test_fresh_install_skips_verification_with_blank_credentials(rig, caplog) -> None:
    result = installer.main([])

    assert result == 0
    assert not any(cmd[:2] == ["systemctl", "is-active"] for cmd in rig.run_calls)
    assert "Service did not start" in caplog.text


def test_rerun_is_idempotent_and_does_not_touch_existing_config(rig) -> None:
    installer.main([])
    first_unit_content = installer.UNIT_PATH.read_text()
    installer.ENV_FILE.write_text("MQTT_HOST=already-configured.example.com\n")
    rig.run_calls.clear()

    # Simulate an already-existing account so account creation is skipped.
    rig.user_exists.return_value = True
    rig.group_exists.return_value = True

    result = installer.main([])

    assert result == 0
    assert not any(cmd[:1] == ["useradd"] for cmd in rig.run_calls)
    assert installer.ENV_FILE.read_text() == "MQTT_HOST=already-configured.example.com\n"
    assert installer.UNIT_PATH.read_text() == first_unit_content


def test_existing_config_triggers_real_startup_verification(rig) -> None:
    installer.ETC_DIR.mkdir(parents=True)
    installer.ENV_FILE.write_text("MQTT_HOST=already-configured.example.com\n")

    result = installer.main([])

    assert result == 0
    assert any(cmd[:2] == ["systemctl", "is-active"] for cmd in rig.run_calls)


def test_failure_rolls_back_everything_created_this_run(rig, mocker) -> None:
    # VENV_DIR is never physically created (venv creation is a mocked
    # subprocess call), so a real spy on rmtree is needed to prove the
    # rollback step actually fired rather than trivially passing because
    # the directory was never there to begin with.
    rmtree_spy = mocker.spy(installer.shutil, "rmtree")

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command[:2] == ["systemctl", "enable"]:
            return _completed(command, returncode=1, stdout="")
        return _completed(command)

    mocker.patch.object(installer.subprocess, "run", side_effect=fake_run)

    result = installer.main([])

    assert result == 1
    assert not installer.ENV_FILE.exists()
    assert not installer.UNIT_PATH.exists()
    assert not installer.ETC_DIR.exists()
    rmtree_spy.assert_any_call(installer.VENV_DIR, ignore_errors=True)
    assert any(cmd[:1] == ["userdel"] for cmd in rig.run_calls)


def test_credential_flags_write_populated_env_and_verify_running(rig) -> None:
    result = installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "demo-user",
            "--mqtt-password",
            "demo-pass",
        ]
    )

    assert result == 0
    content = installer.ENV_FILE.read_text()
    assert "MQTT_HOST=broker.example.com" in content
    assert "MQTT_USERNAME=demo-user" in content
    assert "MQTT_PASSWORD=demo-pass" in content
    assert "MQTT_PORT=8883" in content
    # Real credentials supplied -> strict start + real verification, not the
    # blank-credential "expected to fail" tolerance path.
    assert any(cmd[:2] == ["systemctl", "is-active"] for cmd in rig.run_calls)


def test_credential_flags_respect_custom_port_and_topic(rig) -> None:
    installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "demo-user",
            "--mqtt-password",
            "demo-pass",
            "--mqtt-port",
            "1883",
            "--mqtt-topic",
            "custom/topic",
        ]
    )

    content = installer.ENV_FILE.read_text()
    assert "MQTT_PORT=1883" in content
    assert "MQTT_TOPIC=custom/topic" in content


def test_credential_flags_do_not_overwrite_existing_config(rig) -> None:
    installer.ETC_DIR.mkdir(parents=True)
    installer.ENV_FILE.write_text("MQTT_HOST=already-configured.example.com\n")

    installer.main(
        [
            "--mqtt-host",
            "new-host.example.com",
            "--mqtt-username",
            "u",
            "--mqtt-password",
            "p",
        ]
    )

    assert installer.ENV_FILE.read_text() == "MQTT_HOST=already-configured.example.com\n"


def test_partial_credential_flags_are_rejected(rig) -> None:
    result = installer.main(["--mqtt-host", "broker.example.com"])

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_mqtt_password_stdin_reads_password_from_stdin(rig, mocker) -> None:
    mocker.patch.object(installer.sys, "stdin", mocker.Mock(readline=lambda: "secret-from-stdin\n"))

    result = installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "demo-user",
            "--mqtt-password-stdin",
        ]
    )

    assert result == 0
    assert "MQTT_PASSWORD=secret-from-stdin" in installer.ENV_FILE.read_text()


def test_mqtt_password_and_password_stdin_together_are_rejected(rig) -> None:
    result = installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "demo-user",
            "--mqtt-password",
            "p",
            "--mqtt-password-stdin",
        ]
    )

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_empty_string_mqtt_host_is_treated_as_not_supplied(rig) -> None:
    """An explicit --mqtt-host '' with real username/password is a partial
    (invalid) credential set, not a blank one - guards against
    'credentials_supplied' and '_ensure_env_file' disagreeing on
    truthiness for this edge case."""
    result = installer.main(
        ["--mqtt-host", "", "--mqtt-username", "demo-user", "--mqtt-password", "demo-pass"]
    )

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_credential_value_containing_newline_is_rejected(rig) -> None:
    result = installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "demo-user",
            "--mqtt-password",
            "bad\npassword",
        ]
    )

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_missing_root_fails_before_touching_anything(rig) -> None:
    installer.system_checks.is_root.return_value = False

    result = installer.main([])

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_fresh_install_provisions_avrdude_and_arduino_cli(rig) -> None:
    installer.main([])

    installer.arduino_provision.ensure_avrdude_installed.assert_called_once_with()
    installer.arduino_provision.ensure_arduino_cli_installed.assert_called_once_with()


def test_avrdude_provisioning_failure_does_not_fail_the_whole_install(rig, caplog) -> None:
    """Best-effort, same as vehicle-software install: ARDUINO_ENABLED can
    be turned on later without a reinstall, so a provisioning failure
    here (typically no network at install time) must not block the
    always-needed OTA/MQTT agent from installing and running."""
    installer.arduino_provision.ensure_avrdude_installed.side_effect = (
        installer.arduino_provision.ProvisionError("network unreachable")
    )

    result = installer.main([])

    assert result == 0
    assert "Could not provision avrdude automatically" in caplog.text
    assert "network unreachable" in caplog.text


def test_arduino_cli_provisioning_failure_does_not_fail_the_whole_install(rig, caplog) -> None:
    installer.arduino_provision.ensure_arduino_cli_installed.side_effect = (
        installer.arduino_provision.ProvisionError("checksum mismatch")
    )

    result = installer.main([])

    assert result == 0
    assert "Could not provision arduino-cli automatically" in caplog.text
    assert "checksum mismatch" in caplog.text


def test_rollback_stack_unwinds_in_reverse_order_and_survives_errors() -> None:
    order: list[str] = []
    stack = installer._RollbackStack()
    stack.push("first", lambda: order.append("first"))
    stack.push("second", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    stack.push("third", lambda: order.append("third"))

    stack.unwind()

    assert order == ["third", "first"]
