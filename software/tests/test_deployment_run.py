"""Tests for software.deployment.run_deployment_dag."""

from __future__ import annotations

import logging

from software.deployment import run_deployment_dag
from software.deployment.dag import DagResult, Task, TaskOutcome


def test_run_deployment_dag_delegates_to_run_dag_with_built_pipeline(mocker) -> None:
    fake_result = DagResult(
        outcomes=[TaskOutcome("x", "success"), TaskOutcome("verify_or_flash_arduino", "success", "flashed+verified: abc")]
    )
    pipeline = [Task(name="x", run=lambda: None)]
    mocker.patch("software.deployment.build_pipeline", return_value=pipeline)
    run_dag = mocker.patch("software.deployment.run_dag", return_value=fake_result)

    result = run_deployment_dag()

    run_dag.assert_called_once_with(pipeline)
    assert result is fake_result


def test_run_deployment_dag_never_raises_on_unexpected_error(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", side_effect=RuntimeError("boom"))

    with caplog.at_level(logging.ERROR):
        result = run_deployment_dag()

    assert result.outcomes == []
    assert "unexpectedly" in caplog.text
    assert "Vehicle software activation FAILED" in caplog.text


def _fake_result(flash_status: str, flash_detail: str = "") -> DagResult:
    return DagResult(
        outcomes=[
            TaskOutcome("bootstrap_environment", "success", "state dir ready"),
            TaskOutcome("validate_environment", "success", "Arduino support enabled"),
            TaskOutcome("compile_arduino_firmware", "success", "compiled: x.hex"),
            TaskOutcome("verify_or_flash_arduino", flash_status, flash_detail),
        ]
    )


def test_logs_activation_success_when_flash_task_genuinely_succeeded(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch(
        "software.deployment.run_dag",
        return_value=_fake_result("success", "flashed+verified: abc123"),
    )

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Vehicle software activation: flashed+verified: abc123" in caplog.text


def test_logs_activation_success_for_a_board_verified_skip(mocker, caplog) -> None:
    """A skip is only a legitimate 'activated' if it was itself confirmed
    against the board (see arduino_updates/__init__.py's check_and_flash) -
    this is exactly that case, not a blind fingerprint-only skip."""
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch(
        "software.deployment.run_dag",
        return_value=_fake_result("success", "skipped: already up to date (verified on-board)"),
    )

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Vehicle software activation: skipped: already up to date" in caplog.text


def test_logs_activation_failure_when_flash_task_failed(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch(
        "software.deployment.run_dag",
        return_value=_fake_result("failed", "avrdude failed after 3 attempt(s): timeout"),
    )

    with caplog.at_level(logging.ERROR):
        run_deployment_dag()

    assert "Vehicle software activation FAILED: avrdude failed" in caplog.text


def test_logs_activation_failure_when_flash_task_was_blocked_by_a_failed_compile(
    mocker, caplog
) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch(
        "software.deployment.run_dag",
        return_value=_fake_result("skipped", "dependency 'compile_arduino_firmware' did not succeed"),
    )

    with caplog.at_level(logging.ERROR):
        run_deployment_dag()

    assert "Vehicle software activation FAILED" in caplog.text


def test_logs_activation_failure_when_flash_task_never_ran_at_all(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch(
        "software.deployment.run_dag",
        return_value=DagResult(outcomes=[TaskOutcome("compile_arduino_firmware", "success")]),
    )

    with caplog.at_level(logging.ERROR):
        run_deployment_dag()

    assert "Vehicle software activation FAILED: flash task did not run at all" in caplog.text


# ---- vehicle-state summary logging (Part 18: state transitions must be
# greppable, never require reconstructing readiness from scattered
# per-task log lines) ----


def test_logs_booting_state_before_the_dag_runs(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch("software.deployment.run_dag", return_value=_fake_result("success", "flashed+verified: abc"))

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Vehicle state: BOOTING" in caplog.text


def test_logs_ready_state_when_flash_task_succeeded(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch("software.deployment.run_dag", return_value=_fake_result("success", "flashed+verified: abc"))

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Vehicle state: READY" in caplog.text
    assert "Environment bootstrap: PASS (state dir ready)" in caplog.text
    assert "Environment validation: PASS (Arduino support enabled)" in caplog.text


def test_logs_not_ready_state_when_flash_task_failed(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch("software.deployment.run_dag", return_value=_fake_result("failed", "timeout"))

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Vehicle state: NOT_READY" in caplog.text


def test_logs_not_ready_state_when_the_dag_raises_unexpectedly(mocker, caplog) -> None:
    mocker.patch("software.deployment.build_pipeline", side_effect=RuntimeError("boom"))

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Vehicle state: NOT_READY" in caplog.text


def test_summary_reports_bootstrap_failure_honestly(mocker, caplog) -> None:
    result = DagResult(
        outcomes=[
            TaskOutcome("bootstrap_environment", "failed", "avrdude not found"),
            TaskOutcome("validate_environment", "skipped", "dependency 'bootstrap_environment' did not succeed"),
        ]
    )
    mocker.patch("software.deployment.build_pipeline", return_value=[])
    mocker.patch("software.deployment.run_dag", return_value=result)

    with caplog.at_level(logging.INFO):
        run_deployment_dag()

    assert "Environment bootstrap: FAILED (avrdude not found)" in caplog.text
    assert "Vehicle state: NOT_READY" in caplog.text
