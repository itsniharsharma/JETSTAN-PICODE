"""Tests for software.handlers - the software.available update path."""

from __future__ import annotations

import logging

from software.deployment.dag import DagResult, TaskOutcome
from software.handlers import (
    CUSTOM_HANDLERS,
    _apply_update_and_activate,
    _handle_software_available,
)


class _ImmediateThread:
    """Stand-in for threading.Thread that runs the target synchronously -
    same pattern jetstan-agent/tests/test_message_router.py already uses
    for its own background-thread handler."""

    def __init__(self, target, args=(), daemon=None) -> None:
        self._target = target
        self._args = args

    def start(self) -> None:
        self._target(*self._args)


def test_software_available_is_registered() -> None:
    assert CUSTOM_HANDLERS["software.available"] is _handle_software_available


def test_software_available_logs_update_and_version(caplog, mocker) -> None:
    mocker.patch("software.handlers.updater.apply_update", return_value=False)

    with caplog.at_level(logging.INFO):
        _handle_software_available({"type": "software.available", "version": "0.0.2"})

    assert "Vehicle software update available" in caplog.text
    assert "Version: 0.0.2" in caplog.text


def test_software_available_spawns_a_background_thread(mocker) -> None:
    thread_cls = mocker.patch("software.handlers.threading.Thread")

    _handle_software_available({"type": "software.available", "version": "0.0.2"})

    thread_cls.assert_called_once_with(
        target=_apply_update_and_activate, args=("0.0.2",), daemon=True
    )
    thread_cls.return_value.start.assert_called_once()


def test_apply_update_and_activate_runs_dag_on_successful_install(mocker) -> None:
    apply_update = mocker.patch("software.handlers.updater.apply_update", return_value=True)
    run_dag = mocker.patch(
        "software.handlers.run_deployment_dag",
        return_value=DagResult(outcomes=[TaskOutcome("t", "success")]),
    )

    _apply_update_and_activate("0.0.2")

    apply_update.assert_called_once_with("0.0.2")
    run_dag.assert_called_once()


def test_apply_update_and_activate_skips_dag_when_install_not_applied(mocker) -> None:
    mocker.patch("software.handlers.updater.apply_update", return_value=False)
    run_dag = mocker.patch("software.handlers.run_deployment_dag")

    _apply_update_and_activate("0.0.2")

    run_dag.assert_not_called()


def test_apply_update_and_activate_logs_warning_when_activation_fails(caplog, mocker) -> None:
    mocker.patch("software.handlers.updater.apply_update", return_value=True)
    mocker.patch(
        "software.handlers.run_deployment_dag",
        return_value=DagResult(outcomes=[TaskOutcome("t", "failed", "boom")]),
    )

    with caplog.at_level(logging.WARNING):
        _apply_update_and_activate("0.0.2")

    assert "activation reported failures" in caplog.text


def test_software_available_end_to_end_installs_and_activates(mocker) -> None:
    """Full path through the real (synchronous-for-testing) thread:
    receiving the MQTT command results in an install attempt followed by
    the existing deployment DAG running - the DAG is the reused
    'activation' mechanism, not a new one invented for this feature."""
    mocker.patch("software.handlers.threading.Thread", _ImmediateThread)
    apply_update = mocker.patch("software.handlers.updater.apply_update", return_value=True)
    run_dag = mocker.patch(
        "software.handlers.run_deployment_dag",
        return_value=DagResult(outcomes=[TaskOutcome("t", "success")]),
    )

    _handle_software_available({"type": "software.available", "version": "0.0.2"})

    apply_update.assert_called_once_with("0.0.2")
    run_dag.assert_called_once()
