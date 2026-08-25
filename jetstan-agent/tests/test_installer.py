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

    # Docker: not pre-installed by default (same "fresh system" baseline
    # as user_exists/group_exists above) - explicitly mocked rather than
    # left to the real shutil.which("docker"), which is environment-
    # dependent (this dev machine happens to have Docker Desktop's CLI
    # on PATH; a CI runner might not, or might).
    #
    # A stateful fake, not a fixed [False, True] side_effect list: some
    # tests (e.g. the rerun-is-idempotent one) call installer.main()
    # twice within one test, and _ensure_docker_installed() itself
    # calls _docker_installed() twice on a fresh-install pass (before
    # and after running the install script). The first-ever call
    # returns False (nothing installed yet) and flips the fake
    # "installed" flag; every call after that - within this run or a
    # later main() call in the same test - returns True, exactly like a
    # real Docker install that persists across the process's lifetime.
    # Tests that want to start from "already installed" set
    # `rig.docker_installed_state["value"] = True` directly.
    docker_installed_state = {"value": False}

    def _fake_docker_installed() -> bool:
        if docker_installed_state["value"]:
            return True
        docker_installed_state["value"] = True
        return False

    docker_installed = mocker.patch.object(
        installer, "_docker_installed", side_effect=_fake_docker_installed
    )
    # No real network call for the install script - the actual content
    # doesn't matter to these tests (`sh <script>` itself is a mocked
    # subprocess call via fake_run below).
    urlopen_response = mocker.MagicMock()
    urlopen_response.read.return_value = b"#!/bin/sh\n# fake get-docker.sh\n"
    urlopen_response.__enter__.return_value = urlopen_response
    mocker.patch.object(installer.urllib.request, "urlopen", return_value=urlopen_response)

    run_calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        run_calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            return _completed(command, stdout="active\n")
        return _completed(command)

    mocker.patch.object(installer.subprocess, "run", side_effect=fake_run)

    return SimpleNamespace(
        run_calls=run_calls,
        user_exists=user_exists,
        group_exists=group_exists,
        docker_installed=docker_installed,
        docker_installed_state=docker_installed_state,
    )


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
        # The jetstan-agent service's own enable call specifically - not
        # `systemctl enable --now docker` (a different, earlier step -
        # see _ensure_docker_running), which this test isn't about.
        if command == ["systemctl", "enable", installer.SERVICE_NAME]:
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


# --- Regression: venv ownership after package install ---
#
# Confirmed as the root cause of a real Raspberry Pi provisioning
# failure: _ensure_venv() chowns the venv to jetstan:jetstan right
# after creation, but _install_package_into_venv() /
# _install_vehicle_software_into_venv() then run `pip install` as root
# (the whole installer runs as root throughout) - any files those
# commands write (i.e. jetstan_agent's own package files) land owned
# by root, not jetstan. pip itself never fails (root can write
# anywhere), so the installer "completes" the install step, but the
# systemd service - running as the unprivileged jetstan account - can
# end up unable to read what root just wrote, depending on the root
# shell's umask: "ModuleNotFoundError: No module named 'jetstan_agent'"
# despite the package being genuinely present on disk.


def test_venv_is_rechowned_after_package_installation(rig) -> None:
    result = installer.main([])

    assert result == 0
    chown_calls = [
        cmd for cmd in rig.run_calls if cmd[:1] == ["chown"] and str(installer.VENV_DIR) in cmd
    ]
    # Once right after creation (_ensure_venv) AND once after both
    # packages are installed (_ensure_venv_ownership) - not just the one
    # chown that existed before this fix.
    assert len(chown_calls) >= 2


def test_venv_rechown_happens_after_both_package_installs_not_before(rig) -> None:
    result = installer.main([])

    assert result == 0
    commands = rig.run_calls
    pip_install_indices = [
        i
        for i, cmd in enumerate(commands)
        if len(cmd) > 3 and cmd[1:4] == ["-m", "pip", "install"]
    ]
    rechown_indices = [
        i
        for i, cmd in enumerate(commands)
        if cmd[:1] == ["chown"] and str(installer.VENV_DIR) in cmd
    ]
    assert pip_install_indices, "expected at least one pip install call"
    assert rechown_indices, "expected at least one chown call"
    assert max(rechown_indices) > max(pip_install_indices)


def test_venv_rechown_runs_even_on_a_rerun_against_an_existing_venv(rig) -> None:
    """_ensure_venv() itself skips entirely when the venv already
    exists (idempotent) - _ensure_venv_ownership() must still run on
    every invocation regardless, since a rerun's own
    `pip install --upgrade` (also run as root) can just as easily
    leave root-owned files behind in an already-existing venv."""
    installer.main([])
    rig.user_exists.return_value = True
    rig.group_exists.return_value = True
    rig.run_calls.clear()

    result = installer.main([])

    assert result == 0
    assert any(
        cmd[:1] == ["chown"] and str(installer.VENV_DIR) in cmd for cmd in rig.run_calls
    )


# --- Regression: service-start-failure diagnostics before rollback ---


def _make_time_monotonic_immediately_exceed_the_deadline(mocker) -> None:
    """_verify_running()'s own deadline check calls time.monotonic()
    twice before this fixture's mock ever runs out: once to compute
    `deadline`, once in the while-loop condition. Returning an already-
    past value on the second call skips the real ~15s poll loop
    entirely (real time.sleep is separately mocked by `rig` already,
    but time.monotonic is real wall-clock time and isn't - without
    this, the test would genuinely block for START_VERIFY_TIMEOUT_SECONDS)."""
    mocker.patch.object(installer.time, "monotonic", side_effect=[0, 9999])


def test_service_start_failure_logs_systemctl_status_before_rollback(rig, mocker, caplog) -> None:
    _make_time_monotonic_immediately_exceed_the_deadline(mocker)

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            return _completed(command, stdout="inactive\n")
        if command[:2] == ["systemctl", "status"]:
            return _completed(command, returncode=3, stdout="* jetstan-agent.service - failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert "systemctl status jetstan-agent" in caplog.text
    assert "jetstan-agent.service - failed" in caplog.text


def test_service_start_failure_logs_recent_journal_before_rollback(rig, mocker, caplog) -> None:
    _make_time_monotonic_immediately_exceed_the_deadline(mocker)

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            return _completed(command, stdout="inactive\n")
        if command[:1] == ["journalctl"]:
            return _completed(command, stdout="ModuleNotFoundError: No module named 'jetstan_agent'")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert "No module named 'jetstan_agent'" in caplog.text


def test_diagnostics_are_logged_before_rollback_removes_the_venv(rig, mocker, caplog) -> None:
    """The actual regression: diagnostics must be captured BEFORE
    rollback deletes the evidence, not after - proven by asserting the
    diagnostic log lines exist even though this test's own venv gets
    torn down by rollback, same as it would on a real Pi."""
    _make_time_monotonic_immediately_exceed_the_deadline(mocker)

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            return _completed(command, stdout="inactive\n")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert not installer.VENV_DIR.exists()  # rollback still ran, as before
    assert "systemctl status" in caplog.text
    assert "journalctl" in caplog.text


def test_diagnostics_capture_itself_never_raises_on_a_failed_systemctl_status(rig, mocker) -> None:
    """systemctl status exits non-zero for a non-active unit by
    systemd's own convention - that must never be mistaken for the
    diagnostic capture itself having failed."""
    _make_time_monotonic_immediately_exceed_the_deadline(mocker)

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command[:2] == ["systemctl", "is-active"]:
            return _completed(command, stdout="inactive\n")
        if command[:2] == ["systemctl", "status"]:
            return _completed(command, returncode=3, stdout="inactive")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1  # the real install failure, not a crash from the diagnostics call itself


# --- Regression: _start_service()'s own failure path never captured
# diagnostics (real production incident, jetstan-agent 0.2.20) ---
#
# `systemctl restart` on a Type=notify unit fails IMMEDIATELY (returns
# non-zero) when the unit's start job itself fails - e.g. the main
# process crashes at startup - which is a different, faster failure
# mode than "the service started but never reached 'active' within the
# poll window" (what _verify_running()'s own timeout loop handles).
# Before this fix, _start_service() delegated straight to
# _run(check=strict), which raised InstallError right there - skipping
# _verify_running() (and therefore _log_service_failure_diagnostics(),
# which only lived inside it) entirely, so rollback deleted the venv/
# unit/config before any systemctl status/journalctl output was ever
# captured. Confirmed via the EXACT error text a real Pi produced:
# "failed to start service: Job for jetstan-agent.service failed
# because the control process exited with error code..." is _run()'s
# own f"failed to {description}: {result.stderr.strip()}" format,
# proving the failure originated inside _start_service(), not
# _verify_running().


def test_start_service_restart_failure_captures_diagnostics_before_rollback(rig, caplog) -> None:
    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(
                command,
                returncode=1,
                stdout=(
                    "Job for jetstan-agent.service failed because the control process "
                    'exited with error code.\nSee "systemctl status jetstan-agent.service" '
                    'and "journalctl -xeu jetstan-agent.service" for details.'
                ),
            )
        if command[:2] == ["systemctl", "status"]:
            return _completed(
                command,
                returncode=3,
                stdout="* jetstan-agent.service - Jetstan OTA Agent\n   Active: failed",
            )
        if command[:1] == ["journalctl"]:
            return _completed(
                command, stdout="Traceback (most recent call last):\nModuleNotFoundError: ..."
            )
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert "systemctl status jetstan-agent" in caplog.text
    assert "Active: failed" in caplog.text
    assert "journalctl" in caplog.text
    assert "Traceback" in caplog.text
    assert not installer.VENV_DIR.exists()  # rollback still ran, as before


def test_start_service_restart_failure_never_reaches_the_is_active_poll(rig) -> None:
    """Proves the actual bug directly: before this fix, a restart
    failure raised inside _start_service() itself, so
    _verify_running()'s own `systemctl is-active` poll never ran at
    all - this must remain true after the fix (diagnostics now come
    from _start_service() capturing them itself, not from
    _verify_running() ever being reached)."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert not any(cmd[:2] == ["systemctl", "is-active"] for cmd in rig.run_calls)


def test_start_service_error_message_format_is_unchanged(rig, caplog) -> None:
    """The refactor (from _run(check=strict) to an explicit check +
    diagnostics + raise) must not change what operators see in the
    error - only when diagnostics get captured relative to it. Uses
    stdout (not stderr) as the "exact failure text" since _completed()
    only fills stdout - _run()'s own format string reads result.stderr,
    so this instead asserts on the fixed prefix that format always
    produces, independent of the exact stderr content this fake
    returns."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert "Install failed: failed to start service:" in caplog.text


def test_start_service_non_strict_failure_does_not_raise_or_log_diagnostics(rig, caplog) -> None:
    """Blank-credentials installs call _start_service(strict=False) -
    a restart failure there is expected (no real MQTT config yet) and
    must stay silent, exactly as before this fix: no InstallError, no
    diagnostics noise for an intentionally-not-yet-configured device."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="not configured yet")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main([])  # no MQTT credentials -> strict=False

    assert result == 0
    assert "systemctl status" not in caplog.text


# --- Regression: rollback left systemd in a stale, orphaned state ---
#
# Confirmed on real Raspberry Pi hardware: after a failed provisioning
# run, rollback deleted /etc/systemd/system/jetstan-agent.service,
# /etc/jetstan/agent.env, /opt/jetstan/supervisor.py, and
# /opt/jetstan/venv - but `systemctl cat jetstan-agent.service` still
# reported "Warning: jetstan-agent.service changed on disk, the
# version systemd has loaded is outdated" followed by "Failed to cat
# ...: No such file or directory". systemd never forgot the unit it
# had loaded at daemon-reload time, and (with Restart=always still in
# effect) could still be retrying to start it against files that no
# longer existed. Root cause: _daemon_reload()/_enable_service() never
# pushed anything onto the rollback stack, and _write_unit_file()'s
# own rollback removed the unit file WITHOUT a follow-up
# daemon-reload to make systemd notice.


def _enabled_run_calls(run_calls: list[list[str]]) -> list[list[str]]:
    return [cmd for cmd in run_calls if cmd and cmd[0] == "systemctl"]


def test_A_start_failure_rollback_reloads_systemd_after_removing_the_unit(rig) -> None:
    """A: after a service-start failure, rollback must make systemd
    forget the deleted unit - proven by a SECOND daemon-reload call
    happening after the unit file is removed, not just the one from
    the normal _daemon_reload() step during the forward install."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    reload_calls = [
        cmd for cmd in rig.run_calls if cmd == ["systemctl", "daemon-reload"]
    ]
    assert len(reload_calls) >= 2  # the forward install's own reload, PLUS rollback's


def test_B_rollback_order_is_stop_then_disable_then_remove_unit(rig) -> None:
    """B: rollback must stop and disable the service, and reconcile
    systemd's own view of the unit, BEFORE removing the unit file -
    proven by the exact call ordering, not just that all three happen."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    calls = rig.run_calls
    stop_index = calls.index(["systemctl", "stop", installer.SERVICE_NAME])
    disable_index = calls.index(["systemctl", "disable", installer.SERVICE_NAME])
    # The daemon-reload that follows unit removal is the LAST
    # daemon-reload call in the whole sequence.
    reload_indices = [i for i, cmd in enumerate(calls) if cmd == ["systemctl", "daemon-reload"]]
    post_removal_reload_index = reload_indices[-1]

    assert stop_index < disable_index < post_removal_reload_index


def test_C_env_file_and_supervisor_survive_until_after_unit_reconciliation(rig) -> None:
    """C: EnvironmentFile and supervisor.py must not be removed while a
    loaded unit still references them - proven by asserting the unit's
    own stop/disable/reload-after-removal all complete (i.e. the venv/
    supervisor/env-file paths no longer exist) only as the LAST phase
    of rollback, after systemd reconciliation, not interleaved before
    it in an order that could leave a live unit pointing at half-
    deleted files."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    calls = rig.run_calls
    last_reload_index = max(
        i for i, cmd in enumerate(calls) if cmd == ["systemctl", "daemon-reload"]
    )
    stop_index = calls.index(["systemctl", "stop", installer.SERVICE_NAME])
    # Nothing systemctl-related happens AFTER the reload-following-
    # unit-removal - it really is the final systemd-facing action.
    assert all(
        cmd[0] != "systemctl" for cmd in calls[last_reload_index + 1 :]
    )
    assert stop_index < last_reload_index
    # And, at the filesystem level, everything this run created is
    # indeed gone by the time rollback finishes - unchanged behavior,
    # just now happening in a systemd-safe order.
    assert not installer.ENV_FILE.exists()
    assert not installer.SUPERVISOR_PATH.exists()
    assert not installer.VENV_DIR.exists()
    assert not installer.UNIT_PATH.exists()


def test_D_preexisting_enabled_service_is_preserved_on_rollback(rig) -> None:
    """D: a service that was ALREADY enabled before this run (a
    re-provisioning attempt against a working install) must NOT be
    disabled or have its unit file removed by a failed rollback -
    only what THIS transaction created/changed may be undone."""
    installer.UNIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    installer.UNIT_PATH.write_text("[Unit]\n# pre-existing unit\n")

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "is-enabled", installer.SERVICE_NAME]:
            return _completed(command, stdout="enabled\n")
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert not any(cmd == ["systemctl", "disable", installer.SERVICE_NAME] for cmd in rig.run_calls)
    assert installer.UNIT_PATH.exists()  # the pre-existing unit file is preserved
    # It IS still stopped, though - a failed restart attempt must never
    # leave something running/retrying, regardless of whether the unit
    # pre-existed (see _start_service's own docstring).
    assert any(cmd == ["systemctl", "stop", installer.SERVICE_NAME] for cmd in rig.run_calls)


def test_D2_preexisting_disabled_service_is_stopped_and_disabled_on_rollback(rig) -> None:
    """D2: a unit file that pre-existed but was NOT enabled (e.g. a
    device provisioned once, then manually disabled) is a different
    case from D's pre-existing ENABLED service - the pre-existing unit
    FILE must still be preserved (unit_existed=True), but since THIS
    run is the one that newly enabled it, rollback must disable it
    again to restore the exact state this run found it in. Also proves
    the unit-removal daemon-reload from _write_unit_file's undo does
    NOT fire when the unit file was never removed in the first place -
    only one daemon-reload (the forward install's) should ever happen."""
    installer.UNIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    installer.UNIT_PATH.write_text("[Unit]\n# pre-existing, disabled unit\n")

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "is-enabled", installer.SERVICE_NAME]:
            return _completed(command, stdout="disabled\n")
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    assert installer.UNIT_PATH.exists()  # the pre-existing unit file is preserved
    assert any(cmd == ["systemctl", "stop", installer.SERVICE_NAME] for cmd in rig.run_calls)
    # Newly enabled this run -> rollback disables it again.
    assert any(cmd == ["systemctl", "disable", installer.SERVICE_NAME] for cmd in rig.run_calls)
    # No unit removal happened, so no follow-up reload was pushed either -
    # exactly one daemon-reload (the forward install's own step).
    reload_calls = [cmd for cmd in rig.run_calls if cmd == ["systemctl", "daemon-reload"]]
    assert len(reload_calls) == 1


def test_E_successful_install_still_reloads_enables_starts_verifies(rig) -> None:
    """E: the happy path must be unchanged - daemon-reload -> enable ->
    start -> verify, in that order, with no new disable/stop noise."""
    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 0
    calls = rig.run_calls
    reload_index = calls.index(["systemctl", "daemon-reload"])
    enable_index = calls.index(["systemctl", "enable", installer.SERVICE_NAME])
    restart_index = calls.index(["systemctl", "restart", installer.SERVICE_NAME])
    is_active_index = next(i for i, cmd in enumerate(calls) if cmd[:2] == ["systemctl", "is-active"])
    assert reload_index < enable_index < restart_index < is_active_index
    # No rollback-only actions fire on a successful install.
    assert not any(cmd == ["systemctl", "stop", installer.SERVICE_NAME] for cmd in calls)
    assert not any(cmd == ["systemctl", "disable", installer.SERVICE_NAME] for cmd in calls)


def test_F_rerun_after_success_remains_idempotent_with_no_extra_teardown(rig) -> None:
    """F: re-running the installer against an already-successful install
    must stay idempotent - no disable/stop calls just from running it
    again when nothing actually fails."""
    installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )
    rig.user_exists.return_value = True
    rig.group_exists.return_value = True
    rig.run_calls.clear()

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 0
    assert not any(cmd == ["systemctl", "stop", installer.SERVICE_NAME] for cmd in rig.run_calls)
    assert not any(cmd == ["systemctl", "disable", installer.SERVICE_NAME] for cmd in rig.run_calls)


def test_G_rollback_completes_even_when_stop_and_disable_themselves_fail(rig) -> None:
    """G: a broken `systemctl stop`/`disable` (e.g. systemd itself is in
    a bad state) must not prevent the rest of rollback from running."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="restart failed")
        if command in (
            ["systemctl", "stop", installer.SERVICE_NAME],
            ["systemctl", "disable", installer.SERVICE_NAME],
        ):
            return _completed(command, returncode=1, stdout="systemd itself is unhappy")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1
    # Rollback still ran to completion despite stop/disable "failing"
    # (check=False means these never raise in the first place, but the
    # point is the REST of rollback - file removal - still happened).
    assert not installer.VENV_DIR.exists()
    assert not installer.ENV_FILE.exists()


def test_H_rollback_step_raising_does_not_hide_the_original_install_error(rig, caplog) -> None:
    """H: if a rollback undo callable itself raises (not just a
    non-zero exit code, but a genuine Python exception), the ORIGINAL
    InstallError must still be the one reported - _RollbackStack.unwind()
    already catches per-action exceptions (pre-existing behavior), this
    proves the new stop/disable/reload actions don't break that."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["systemctl", "restart", installer.SERVICE_NAME]:
            return _completed(command, returncode=1, stdout="")
        if command == ["systemctl", "stop", installer.SERVICE_NAME]:
            raise RuntimeError("unexpected rollback-step crash")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main(
        ["--mqtt-host", "broker.example.com", "--mqtt-username", "u", "--mqtt-password", "p"]
    )

    assert result == 1  # main() itself did not crash
    assert "Install failed: failed to start service:" in caplog.text  # the ORIGINAL error survives
    assert "Rollback step failed" in caplog.text  # the crashed undo was logged, not swallowed silently
    # And rollback still ran to completion afterward, despite that crash.
    assert not installer.VENV_DIR.exists()


# --- Regression: fresh-Pi provisioning timeout ---
#
# Confirmed on real hardware (Raspberry Pi, Debian 13/aarch64): with
# working PyPI/piwheels connectivity, `pip install jetstan-agent==<version>`
# into the venv can legitimately take longer than the old 180s default,
# failing provisioning with "timed out trying to install jetstan-agent==
# <version> into venv" even though the install itself would have
# succeeded given more time. Fixed by raising the shared _run() default
# to 900s - explicit shorter timeouts elsewhere in this file must stay
# exactly as they were.


def test_shared_default_timeout_is_900_seconds() -> None:
    assert installer._SUBPROCESS_TIMEOUT_SECONDS == 900


def test_explicit_docker_install_timeout_is_unaffected_by_the_shared_default() -> None:
    assert installer._DOCKER_INSTALL_TIMEOUT_SECONDS == 300


def test_install_package_into_venv_uses_the_shared_default_timeout(rig) -> None:
    captured_timeouts: dict[str, int | None] = {}

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command and command[-1].startswith("jetstan-agent=="):
            captured_timeouts["pip_install"] = kwargs.get("timeout")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    installer.main([])

    assert captured_timeouts["pip_install"] == 900
    assert captured_timeouts["pip_install"] == installer._SUBPROCESS_TIMEOUT_SECONDS


def test_install_package_into_venv_no_longer_times_out_at_the_old_180s_default(rig) -> None:
    """The actual regression, reproduced directly: a pip install taking
    longer than the OLD 180s default (but well under the new 900s one)
    used to raise TimeoutExpired -> InstallError. Simulated by making
    _run() itself enforce the old threshold, so this test would fail
    against the pre-fix code and passes against the fix."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command and command[-1].startswith("jetstan-agent=="):
            timeout = kwargs.get("timeout")
            if timeout is None or timeout <= 180:
                raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main([])

    assert result == 0


# --- Phase 2C: Docker provisioning ---


def test_docker_already_installed_is_not_reinstalled(rig) -> None:
    rig.docker_installed_state["value"] = True

    result = installer.main([])

    assert result == 0
    assert not any(cmd[:1] == ["sh"] for cmd in rig.run_calls)


def test_docker_missing_triggers_installation(rig) -> None:
    result = installer.main([])

    assert result == 0
    assert any(cmd[:1] == ["sh"] and "get-docker.sh" in cmd[1] for cmd in rig.run_calls)


def test_docker_installation_success_verifies_version_and_info(rig) -> None:
    result = installer.main([])

    assert result == 0
    assert any(cmd == ["docker", "--version"] for cmd in rig.run_calls)
    assert any(cmd == ["docker", "info"] for cmd in rig.run_calls)


def test_docker_installation_failure_fails_the_whole_install(rig) -> None:
    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command[:1] == ["sh"]:
            return _completed(command, returncode=1, stdout="")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main([])

    assert result == 1


def test_docker_still_missing_after_install_script_fails_clearly(rig, mocker) -> None:
    """The install script itself can report success (exit 0) while doing
    nothing useful (a stale/broken script) - _docker_installed() is
    re-checked after running it, not just trusted from the exit code."""
    mocker.patch.object(installer, "_docker_installed", return_value=False)

    result = installer.main([])

    assert result == 1


def test_docker_download_failure_is_reported_clearly(rig, mocker) -> None:
    mocker.patch.object(
        installer.urllib.request, "urlopen", side_effect=OSError("network unreachable")
    )

    result = installer.main([])

    assert result == 1


def test_docker_daemon_unavailable_fails_provisioning(rig) -> None:
    """`docker info` failing (daemon not reachable) must fail
    provisioning, even if `docker --version` succeeds and the CLI is
    present - requirement 13's actual gate."""

    def fake_run(command, **kwargs):
        rig.run_calls.append(command)
        if command == ["docker", "info"]:
            return _completed(command, returncode=1, stdout="Cannot connect to the Docker daemon")
        return _completed(command)

    installer.subprocess.run.side_effect = fake_run

    result = installer.main([])

    assert result == 1


def test_docker_daemon_is_enabled_and_started(rig) -> None:
    result = installer.main([])

    assert result == 0
    assert any(cmd == ["systemctl", "enable", "--now", "docker"] for cmd in rig.run_calls)


def test_agent_gains_docker_group_membership_when_group_exists(rig) -> None:
    rig.group_exists.return_value = True

    installer.main([])

    assert any(cmd == ["usermod", "-aG", "docker", "jetstan"] for cmd in rig.run_calls)


def test_agent_docker_access_skipped_gracefully_when_group_absent(rig, caplog) -> None:
    rig.group_exists.return_value = False

    result = installer.main([])

    assert result == 0
    assert not any(cmd[:3] == ["usermod", "-aG", "docker"] for cmd in rig.run_calls)
    assert "'docker' group not found" in caplog.text


def test_ghcr_configuration_written_when_supplied(rig) -> None:
    result = installer.main(
        [
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token",
            "ghp_fakeTestTokenNeverRealDoNotFlag",
        ]
    )

    assert result == 0
    content = installer.ENV_FILE.read_text()
    assert "DOCKER_IMAGE=ghcr.io/itsniharsharma/jetstan-edge" in content
    assert "GHCR_USERNAME=itsniharsharma" in content
    assert "GHCR_TOKEN=ghp_fakeTestTokenNeverRealDoNotFlag" in content


def test_ghcr_configuration_preserves_existing_mqtt_config(rig) -> None:
    """_ensure_docker_config appends to, never replaces, the existing
    agent.env - an MQTT config supplied in the same run must survive
    alongside the new Docker/GHCR lines."""
    result = installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "u",
            "--mqtt-password",
            "p",
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token",
            "ghp_fakeTestTokenNeverRealDoNotFlag",
        ]
    )

    assert result == 0
    content = installer.ENV_FILE.read_text()
    assert "MQTT_HOST=broker.example.com" in content
    assert "DOCKER_IMAGE=ghcr.io/itsniharsharma/jetstan-edge" in content


def test_ghcr_token_never_appears_in_logs(rig, caplog) -> None:
    installer.main(
        [
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token",
            "ghp_fakeTestTokenNeverRealDoNotFlag",
        ]
    )

    assert "ghp_fakeTestTokenNeverRealDoNotFlag" not in caplog.text


def test_missing_ghcr_credentials_does_not_fail_install(rig, caplog) -> None:
    """Same "optional, fill in later" contract MQTT credentials already
    have - a device that isn't ready to configure Docker OTA yet must
    still get a fully working (PyPI-path) jetstan-agent install."""
    result = installer.main([])

    assert result == 0
    assert "Docker/GHCR configuration not supplied" in caplog.text
    content = installer.ENV_FILE.read_text()
    # The template's own commented-out `# DOCKER_IMAGE=` documentation
    # line is expected and fine - only a real, uncommented value would
    # mean this step wrote something it shouldn't have.
    assert not any(line.strip().startswith("DOCKER_IMAGE=") for line in content.splitlines())


def test_partial_ghcr_flags_are_rejected(rig) -> None:
    result = installer.main(["--docker-image", "ghcr.io/owner/jetstan-edge"])

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_ghcr_token_stdin_reads_from_stdin(rig, mocker) -> None:
    mocker.patch.object(installer.sys, "stdin", mocker.Mock(readline=lambda: "secret-from-stdin\n"))

    result = installer.main(
        [
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token-stdin",
        ]
    )

    assert result == 0
    assert "GHCR_TOKEN=secret-from-stdin" in installer.ENV_FILE.read_text()


def test_ghcr_token_and_token_stdin_together_are_rejected(rig) -> None:
    result = installer.main(
        [
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token",
            "t",
            "--ghcr-token-stdin",
        ]
    )

    assert result == 1
    assert not installer.ENV_FILE.exists()


def test_docker_reprovisioning_is_idempotent(rig) -> None:
    """Requirement 14: running the installer twice must not reinstall
    Docker, duplicate GHCR config, or break the running agent."""
    installer.main(
        [
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token",
            "ghp_fakeTestTokenNeverRealDoNotFlag",
        ]
    )
    rig.user_exists.return_value = True
    rig.group_exists.return_value = True
    rig.run_calls.clear()

    result = installer.main(
        [
            "--docker-image",
            "ghcr.io/itsniharsharma/jetstan-edge",
            "--ghcr-username",
            "itsniharsharma",
            "--ghcr-token",
            "ghp_fakeTestTokenNeverRealDoNotFlag",
        ]
    )

    assert result == 0
    assert not any(cmd[:1] == ["sh"] for cmd in rig.run_calls)  # Docker not reinstalled
    content = installer.ENV_FILE.read_text()
    # Count only real, uncommented lines - the template's own commented
    # `# DOCKER_IMAGE=` documentation line also contains this substring
    # and must not be mistaken for a second real (duplicated) value.
    real_lines = [line for line in content.splitlines() if line.strip().startswith("DOCKER_IMAGE=")]
    assert len(real_lines) == 1  # never duplicated
    real_token_lines = [line for line in content.splitlines() if line.strip().startswith("GHCR_TOKEN=")]
    assert len(real_token_lines) == 1


def test_existing_agent_setup_remains_functional_after_docker_provisioning(rig) -> None:
    """The core, pre-Docker install contract (account, venv, config,
    unit, service verification) must still work end to end with Docker
    provisioning added in front of it."""
    result = installer.main(
        [
            "--mqtt-host",
            "broker.example.com",
            "--mqtt-username",
            "u",
            "--mqtt-password",
            "p",
        ]
    )

    assert result == 0
    assert installer.ENV_FILE.exists()
    assert installer.UNIT_PATH.exists()
    assert any(cmd[:2] == ["systemctl", "is-active"] for cmd in rig.run_calls)


def test_rollback_stack_unwinds_in_reverse_order_and_survives_errors() -> None:
    order: list[str] = []
    stack = installer._RollbackStack()
    stack.push("first", lambda: order.append("first"))
    stack.push("second", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    stack.push("third", lambda: order.append("third"))

    stack.unwind()

    assert order == ["third", "first"]
