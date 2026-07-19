"""Tests for jetstan_agent.service_cli."""

import subprocess

from jetstan_agent import service_cli


def _ok(returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode)


def test_status_invokes_systemctl(mocker) -> None:
    run = mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok())
    assert service_cli.status() == 0
    run.assert_called_once_with(["systemctl", "status", "jetstan-agent"])


def test_start_invokes_systemctl(mocker) -> None:
    run = mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok())
    service_cli.start()
    run.assert_called_once_with(["systemctl", "start", "jetstan-agent"])


def test_stop_invokes_systemctl(mocker) -> None:
    run = mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok())
    service_cli.stop()
    run.assert_called_once_with(["systemctl", "stop", "jetstan-agent"])


def test_restart_invokes_systemctl(mocker) -> None:
    run = mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok())
    service_cli.restart()
    run.assert_called_once_with(["systemctl", "restart", "jetstan-agent"])


def test_logs_follows_by_default(mocker) -> None:
    run = mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok())
    service_cli.logs(lines=50)
    run.assert_called_once_with(["journalctl", "-u", "jetstan-agent", "-n", "50", "-f"])


def test_logs_without_follow(mocker) -> None:
    run = mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok())
    service_cli.logs(lines=25, follow=False)
    run.assert_called_once_with(["journalctl", "-u", "jetstan-agent", "-n", "25"])


def test_returncode_is_passed_through(mocker) -> None:
    mocker.patch("jetstan_agent.service_cli.subprocess.run", return_value=_ok(3))
    assert service_cli.status() == 3
