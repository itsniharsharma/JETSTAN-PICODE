"""Tests for software.deployment.run_deployment_dag."""

from __future__ import annotations

import logging

from software.deployment import run_deployment_dag
from software.deployment.dag import DagResult, Task, TaskOutcome


def test_run_deployment_dag_delegates_to_run_dag_with_built_pipeline(mocker) -> None:
    fake_result = DagResult(outcomes=[TaskOutcome("x", "success")])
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
