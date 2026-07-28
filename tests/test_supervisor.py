"""Tests for jetstan_agent.templates.supervisor.

This file is never imported this way in production (see its own module
docstring - only the standalone copy at /opt/jetstan/supervisor.py ever
actually runs) but is fully unit-testable as a normal module, since
jetstan_agent/templates/ is a real package.

Every OS-facing call (subprocess, file I/O) is mocked - same convention
as test_installer.py.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from jetstan_agent.templates import supervisor


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def marker_path(tmp_path, mocker):
    path = tmp_path / "update_state.json"
    mocker.patch.object(supervisor, "MARKER_PATH", path)
    return path


# --- read_marker / write_marker: fail open, never a crash source --------


def test_read_marker_returns_none_when_missing(marker_path) -> None:
    assert supervisor.read_marker() is None


def test_read_marker_returns_none_on_corrupt_json(marker_path) -> None:
    marker_path.write_text("{not valid json")
    assert supervisor.read_marker() is None


def test_read_marker_returns_parsed_dict(marker_path) -> None:
    marker_path.write_text(json.dumps({"target_version": "1.2.3"}))
    assert supervisor.read_marker() == {"target_version": "1.2.3"}


def test_write_marker_round_trips(marker_path) -> None:
    supervisor.write_marker({"a": 1})
    assert json.loads(marker_path.read_text()) == {"a": 1}


def test_write_marker_survives_failure(mocker, marker_path) -> None:
    mocker.patch("os.replace", side_effect=OSError("disk full"))
    supervisor.write_marker({"a": 1})  # must not raise


# --- get_installed_version -----------------------------------------------


def test_get_installed_version_returns_version_on_success(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run",
        return_value=_completed(0, stdout="1.2.3\n"),
    )
    assert supervisor.get_installed_version() == "1.2.3"


def test_get_installed_version_returns_none_on_nonzero_exit(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run", return_value=_completed(1)
    )
    assert supervisor.get_installed_version() is None


def test_get_installed_version_returns_none_on_exception(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run", side_effect=OSError("no python")
    )
    assert supervisor.get_installed_version() is None


# --- attempt_downgrade -----------------------------------------------------


def test_attempt_downgrade_returns_true_on_success(mocker) -> None:
    run = mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run", return_value=_completed(0)
    )
    assert supervisor.attempt_downgrade("1.2.2") is True
    command = run.call_args.args[0]
    assert command[-1] == "jetstan-agent==1.2.2"
    assert "--no-deps" in command


def test_attempt_downgrade_returns_false_on_pip_failure(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run",
        return_value=_completed(1, stderr="network unreachable"),
    )
    assert supervisor.attempt_downgrade("1.2.2") is False


def test_attempt_downgrade_returns_false_on_exception(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run", side_effect=OSError("boom")
    )
    assert supervisor.attempt_downgrade("1.2.2") is False


# --- launch_agent ------------------------------------------------------


def test_launch_agent_returns_child_exit_code(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run", return_value=_completed(7)
    )
    assert supervisor.launch_agent() == 7


def test_launch_agent_returns_1_on_exception(mocker) -> None:
    mocker.patch(
        "jetstan_agent.templates.supervisor.subprocess.run", side_effect=OSError("boom")
    )
    assert supervisor.launch_agent() == 1


# --- decide_and_run: the actual rollback decision --------------------------


def test_decide_and_run_launches_normally_with_no_marker(marker_path, mocker) -> None:
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    assert supervisor.decide_and_run() == 0
    launch.assert_called_once()


def test_decide_and_run_launches_normally_when_marker_is_stale(marker_path, mocker) -> None:
    marker_path.write_text(json.dumps({"target_version": "1.2.3", "previous_version": "1.2.2"}))
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.5.0")  # different
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    launch.assert_called_once()


def test_decide_and_run_launches_normally_when_version_lookup_fails(marker_path, mocker) -> None:
    marker_path.write_text(json.dumps({"target_version": "1.2.3", "previous_version": "1.2.2"}))
    mocker.patch.object(supervisor, "get_installed_version", return_value=None)
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    launch.assert_called_once()


def test_decide_and_run_increments_attempts_and_launches_below_threshold(
    marker_path, mocker
) -> None:
    marker_path.write_text(
        json.dumps(
            {
                "target_version": "1.2.3",
                "previous_version": "1.2.2",
                "attempts": 0,
                "rollback_attempted": False,
            }
        )
    )
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.2.3")
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    launch.assert_called_once()
    persisted = json.loads(marker_path.read_text())
    assert persisted["attempts"] == 1


def test_decide_and_run_persists_attempt_count_before_deciding(marker_path, mocker) -> None:
    """A crash right after this point still leaves the next boot with the
    correct count - verified by checking the file, not just a mock call."""
    marker_path.write_text(
        json.dumps(
            {
                "target_version": "1.2.3",
                "previous_version": "1.2.2",
                "attempts": supervisor.ATTEMPT_THRESHOLD - 1,
                "rollback_attempted": False,
            }
        )
    )
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.2.3")
    mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    assert json.loads(marker_path.read_text())["attempts"] == supervisor.ATTEMPT_THRESHOLD


def test_decide_and_run_triggers_rollback_once_threshold_exceeded(marker_path, mocker) -> None:
    marker_path.write_text(
        json.dumps(
            {
                "target_version": "1.3.0",
                "previous_version": "1.2.2",
                "attempts": supervisor.ATTEMPT_THRESHOLD,  # about to become threshold+1
                "rollback_attempted": False,
            }
        )
    )
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.3.0")
    downgrade = mocker.patch.object(supervisor, "attempt_downgrade", return_value=True)
    launch = mocker.patch.object(supervisor, "launch_agent")

    result = supervisor.decide_and_run()

    downgrade.assert_called_once_with("1.2.2")
    launch.assert_not_called()  # doesn't run the known-bad version again this boot
    assert result == 1  # non-zero -> systemd relaunches into the downgraded version
    persisted = json.loads(marker_path.read_text())
    assert persisted == {
        "target_version": "1.2.2",
        "previous_version": "1.2.2",
        "attempts": 0,
        "rollback_attempted": True,
    }


def test_decide_and_run_falls_back_to_launch_when_downgrade_fails(marker_path, mocker) -> None:
    marker_path.write_text(
        json.dumps(
            {
                "target_version": "1.3.0",
                "previous_version": "1.2.2",
                "attempts": supervisor.ATTEMPT_THRESHOLD,
                "rollback_attempted": False,
            }
        )
    )
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.3.0")
    mocker.patch.object(supervisor, "attempt_downgrade", return_value=False)
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    launch.assert_called_once()  # best effort this round; will retry downgrade next boot


def test_decide_and_run_gives_up_after_rollback_already_failed(marker_path, mocker) -> None:
    """No infinite ping-pong between two bad versions: once a rollback has
    already been attempted and is still failing, stop intervening."""
    marker_path.write_text(
        json.dumps(
            {
                "target_version": "1.2.2",
                "previous_version": "1.2.2",
                "attempts": supervisor.ATTEMPT_THRESHOLD,
                "rollback_attempted": True,
            }
        )
    )
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.2.2")
    downgrade = mocker.patch.object(supervisor, "attempt_downgrade")
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    downgrade.assert_not_called()
    launch.assert_called_once()


def test_decide_and_run_launches_when_no_previous_version_recorded(marker_path, mocker) -> None:
    marker_path.write_text(
        json.dumps(
            {
                "target_version": "1.3.0",
                "previous_version": None,
                "attempts": supervisor.ATTEMPT_THRESHOLD,
                "rollback_attempted": False,
            }
        )
    )
    mocker.patch.object(supervisor, "get_installed_version", return_value="1.3.0")
    downgrade = mocker.patch.object(supervisor, "attempt_downgrade")
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    supervisor.decide_and_run()

    downgrade.assert_not_called()
    launch.assert_called_once()


# --- main(): the ultimate safety net ---------------------------------------


def test_main_falls_back_to_launch_on_unexpected_error(mocker) -> None:
    mocker.patch.object(supervisor, "decide_and_run", side_effect=RuntimeError("bug"))
    launch = mocker.patch.object(supervisor, "launch_agent", return_value=0)

    assert supervisor.main() == 0
    launch.assert_called_once()


def test_main_returns_decide_and_runs_result_on_success(mocker) -> None:
    mocker.patch.object(supervisor, "decide_and_run", return_value=3)

    assert supervisor.main() == 3
