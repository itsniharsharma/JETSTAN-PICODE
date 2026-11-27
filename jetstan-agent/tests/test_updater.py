"""Tests for jetstan_agent.updater."""

import json
import subprocess

import pytest

from jetstan_agent import config, updater


def _completed(returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


@pytest.fixture(autouse=True)
def _no_real_marker_writes(mocker, tmp_path):
    """Redirect the marker path under tmp_path so these tests never touch
    a real /var/lib/jetstan, and so marker-writing tests can inspect the
    real file the atomic_write helper produces."""
    mocker.patch.object(updater, "_UPDATE_MARKER_PATH", tmp_path / "update_state.json")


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
        return_value=_completed(0),
    )

    result = updater.apply_update("1.3.0")

    assert result is True
    command = run.call_args.args[0]
    assert command[-1] == "jetstan-agent==1.3.0"
    assert "install" in command
    assert "--upgrade" in command
    # An OTA push must only ever touch jetstan-agent's own code - see
    # _run_pip_upgrade's docstring for why dependencies are pinned exactly
    # and deliberately excluded from this call.
    assert "--no-deps" in command


def test_apply_update_without_version_uses_unpinned_upgrade(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    run = mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        return_value=_completed(0),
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
            _completed(1, "not found yet"),
            _completed(1, "not found yet"),
            _completed(0),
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
        return_value=_completed(1, "network unreachable"),
    )

    assert updater.apply_update("1.3.0") is False
    assert run.call_count == config.DEFAULT_UPDATE_MAX_ATTEMPTS
    assert sleep.call_count == config.DEFAULT_UPDATE_MAX_ATTEMPTS - 1


def test_apply_update_respects_configured_max_attempts(mocker, monkeypatch) -> None:
    monkeypatch.setenv("JETSTAN_UPDATE_MAX_ATTEMPTS", "2")
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    mocker.patch("jetstan_agent.updater.time.sleep")
    run = mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        return_value=_completed(1, "network unreachable"),
    )

    assert updater.apply_update("1.3.0") is False
    assert run.call_count == 2


def test_apply_update_respects_configured_retry_delay(mocker, monkeypatch) -> None:
    monkeypatch.setenv("JETSTAN_UPDATE_RETRY_DELAY_SECONDS", "5")
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    sleep = mocker.patch("jetstan_agent.updater.time.sleep")
    mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        side_effect=[_completed(1, "x"), _completed(0)],
    )

    updater.apply_update("1.3.0")

    sleep.assert_called_once_with(5)


def test_apply_update_treats_timeout_as_a_failed_attempt(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    mocker.patch("jetstan_agent.updater.time.sleep")
    mocker.patch(
        "jetstan_agent.updater.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="pip", timeout=300),
    )

    assert updater.apply_update("1.3.0") is False


def test_apply_update_writes_rollback_marker_on_success(mocker) -> None:
    mocker.patch(
        "jetstan_agent.updater.current_version",
        side_effect=["1.2.3", "1.3.0"],  # before upgrade, then after (re-checked)
    )
    mocker.patch("jetstan_agent.updater.subprocess.run", return_value=_completed(0))

    updater.apply_update("1.3.0")

    marker = json.loads(updater._UPDATE_MARKER_PATH.read_text())
    assert marker == {
        "target_version": "1.3.0",
        "previous_version": "1.2.3",
        "attempts": 0,
        "rollback_attempted": False,
    }


def test_apply_update_writes_marker_using_actually_installed_version(mocker) -> None:
    """Covers the unpinned-upgrade case: target_version=None going in, but
    the marker must record whatever version pip actually resolved, not
    the (missing) request - re-checked via current_version() after the
    upgrade, not trusted from the caller's argument."""
    mocker.patch(
        "jetstan_agent.updater.current_version",
        side_effect=["1.2.3", "1.4.0"],
    )
    mocker.patch("jetstan_agent.updater.subprocess.run", return_value=_completed(0))

    updater.apply_update(None)

    marker = json.loads(updater._UPDATE_MARKER_PATH.read_text())
    assert marker["target_version"] == "1.4.0"
    assert marker["previous_version"] == "1.2.3"


def test_apply_update_does_not_write_marker_on_failure(mocker) -> None:
    mocker.patch("jetstan_agent.updater.current_version", return_value="1.2.3")
    mocker.patch("jetstan_agent.updater.time.sleep")
    mocker.patch(
        "jetstan_agent.updater.subprocess.run", return_value=_completed(1, "network unreachable")
    )

    updater.apply_update("1.3.0")

    assert not updater._UPDATE_MARKER_PATH.exists()


def test_write_pending_update_marker_survives_write_failure(mocker) -> None:
    mocker.patch.object(updater, "atomic_write", side_effect=OSError("disk full"))

    updater._write_pending_update_marker(previous_version="1.2.3", target_version="1.3.0")
    # must not raise


def test_mark_update_healthy_clears_marker() -> None:
    updater._UPDATE_MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
    updater._UPDATE_MARKER_PATH.write_text("{}")

    updater.mark_update_healthy()

    assert not updater._UPDATE_MARKER_PATH.exists()


def test_mark_update_healthy_is_a_no_op_when_no_marker_exists() -> None:
    updater.mark_update_healthy()  # must not raise


def test_mark_update_healthy_survives_unlink_failure(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.unlink.side_effect = OSError("permission denied")
    mocker.patch.object(updater, "_UPDATE_MARKER_PATH", fake_path)

    updater.mark_update_healthy()  # must not raise


def test_trigger_restart_shuts_down_logging_and_exits(mocker) -> None:
    shutdown = mocker.patch("jetstan_agent.updater.logging.shutdown")
    exit_mock = mocker.patch("jetstan_agent.updater.os._exit")

    updater.trigger_restart()

    shutdown.assert_called_once()
    exit_mock.assert_called_once_with(0)


def test_update_on_probation_tracks_the_pending_marker(mocker, tmp_path) -> None:
    marker = tmp_path / "update_state.json"
    mocker.patch.object(updater, "_UPDATE_MARKER_PATH", marker)

    assert updater.update_on_probation() is False
    marker.write_text("{}")
    assert updater.update_on_probation() is True
    updater.mark_update_healthy()
    assert updater.update_on_probation() is False
