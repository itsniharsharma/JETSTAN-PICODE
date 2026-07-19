"""Tests for jetstan_agent.cli.

`run` is the in-process foreground agent (used by ExecStart=); the
other subcommands operate on the systemd service via `service_cli`.
These are kept as distinct code paths precisely so "start" can't mean
both things at once.
"""

from __future__ import annotations

from jetstan_agent.cli import main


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
