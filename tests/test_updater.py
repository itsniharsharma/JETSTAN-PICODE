"""Tests for jetstan_agent.updater."""

import subprocess

from jetstan_agent import updater


def test_apply_update_skips_when_version_matches(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    run = mocker.patch("jetstan_agent.updater.subprocess.run")

    result = updater.apply_update("1.2.3")

    assert result is False
    run.assert_not_called()


def test_apply_update_runs_pip_upgrade_for_pinned_version(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    run = mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    result = updater.apply_update("1.3.0")

    assert result is True
    command = run.call_args.args[0]
    assert command[-1] == "jetstan-agent==1.3.0"
    assert "install" in command
    assert "--upgrade" in command


def test_apply_update_without_version_uses_unpinned_upgrade(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    run = mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
    )

    result = updater.apply_update(None)

    assert result is True
    assert run.call_args.args[0][-1] == "jetstan-agent"


def test_apply_update_retries_then_succeeds(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    sleep = mocker.patch("jetstan_agent.updater.time.sleep")
    run = mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        side_effect=[
            subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="not found yet"),
            subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="not found yet"),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
        ],
    )

    assert updater.apply_update("1.3.0") is True
    assert run.call_count == 3
    assert sleep.call_count == 2


def test_apply_update_returns_false_after_exhausting_retries(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    sleep = mocker.patch("jetstan_agent.updater.time.sleep")
    run = mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="network unreachable"
        ),
    )

    assert updater.apply_update("1.3.0") is False
    assert run.call_count == updater._MAX_ATTEMPTS
    assert sleep.call_count == updater._MAX_ATTEMPTS - 1


def test_apply_update_treats_timeout_as_a_failed_attempt(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    mocker.patch("jetstan_agent.updater.time.sleep")
    mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="pip", timeout=300),
    )

    assert updater.apply_update("1.3.0") is False


def test_trigger_restart_shuts_down_logging_and_exits(mocker) -> None:
    shutdown = mocker.patch("jetstan_agent.updater.logging.shutdown")
    exit_mock = mocker.patch("jetstan_agent.updater.os._exit")

    updater.trigger_restart()

    shutdown.assert_called_once()
    exit_mock.assert_called_once_with(0)
