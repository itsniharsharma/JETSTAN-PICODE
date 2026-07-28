"""Tests for jetstan_agent.cli.

`run` is the in-process foreground agent (used by ExecStart=); the
other subcommands operate on the systemd service via `service_cli`.
These are kept as distinct code paths precisely so "start" can't mean
both things at once.
"""

from __future__ import annotations

import builtins

from jetstan_agent.cli import _run, main
from jetstan_agent.config import ConfigError


def test_bare_invocation_defaults_to_run(mocker) -> None:
    run = mocker.patch("jetstan_agent.cli._run", return_value=0)

    assert main([]) == 0
    run.assert_called_once()


def test_run_subcommand_invokes_foreground_agent(mocker) -> None:
    run = mocker.patch("jetstan_agent.cli._run", return_value=0)

    assert main(["run"]) == 0
    run.assert_called_once()


def test_status_delegates_to_service_cli(mocker) -> None:
    status = mocker.patch("jetstan_agent.cli.service_cli.status", return_value=0)

    assert main(["status"]) == 0
    status.assert_called_once()


def test_start_delegates_to_service_cli(mocker) -> None:
    start = mocker.patch("jetstan_agent.cli.service_cli.start", return_value=0)

    assert main(["start"]) == 0
    start.assert_called_once()


def test_stop_delegates_to_service_cli(mocker) -> None:
    stop = mocker.patch("jetstan_agent.cli.service_cli.stop", return_value=0)

    assert main(["stop"]) == 0
    stop.assert_called_once()


def test_restart_delegates_to_service_cli(mocker) -> None:
    restart = mocker.patch("jetstan_agent.cli.service_cli.restart", return_value=0)

    assert main(["restart"]) == 0
    restart.assert_called_once()


def test_logs_delegates_with_default_lines_and_follow(mocker) -> None:
    logs = mocker.patch("jetstan_agent.cli.service_cli.logs", return_value=0)

    assert main(["logs"]) == 0
    logs.assert_called_once_with(lines=100, follow=True)


def test_logs_respects_lines_and_no_follow_flags(mocker) -> None:
    logs = mocker.patch("jetstan_agent.cli.service_cli.logs", return_value=0)

    assert main(["logs", "-n", "25", "--no-follow"]) == 0
    logs.assert_called_once_with(lines=25, follow=False)


def test_run_returns_error_and_never_starts_agent_on_bad_config(mocker) -> None:
    mocker.patch("jetstan_agent.cli.MQTTConfig.from_env", side_effect=ConfigError("bad config"))
    sync = mocker.patch("jetstan_agent.cli._sync_arduino_firmware")
    agent_cls = mocker.patch("jetstan_agent.cli.JetstanAgent")

    assert _run() == 1
    sync.assert_not_called()
    agent_cls.assert_not_called()


def test_run_syncs_arduino_firmware_before_starting_the_agent(mocker) -> None:
    mocker.patch("jetstan_agent.cli.MQTTConfig.from_env", return_value="fake-config")
    sync = mocker.patch("jetstan_agent.cli._sync_arduino_firmware")
    agent_cls = mocker.patch("jetstan_agent.cli.JetstanAgent")

    assert _run() == 0
    sync.assert_called_once()
    agent_cls.assert_called_once_with(config="fake-config")
    agent_cls.return_value.run.assert_called_once()


def test_sync_arduino_firmware_is_a_no_op_when_software_package_missing(mocker) -> None:
    from jetstan_agent.cli import _sync_arduino_firmware

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "software.arduino_updates":
            raise ImportError("no module named software.arduino_updates")
        return real_import(name, *args, **kwargs)

    mocker.patch("builtins.__import__", side_effect=fake_import)

    _sync_arduino_firmware()  # must not raise


def test_sync_arduino_firmware_delegates_to_sync_firmware_safe(mocker) -> None:
    from jetstan_agent.cli import _sync_arduino_firmware

    sync_firmware_safe = mocker.patch("software.arduino_updates.sync_firmware_safe")

    _sync_arduino_firmware()

    sync_firmware_safe.assert_called_once()
