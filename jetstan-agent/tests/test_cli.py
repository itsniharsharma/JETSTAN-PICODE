"""Tests for jetstan_agent.cli.

`run` is the in-process foreground agent (used by ExecStart=); the
other subcommands operate on the systemd service via `service_cli`.
These are kept as distinct code paths precisely so "start" can't mean
both things at once.
"""

from __future__ import annotations

import builtins
import threading

import pytest

from jetstan_agent.cli import _run, main
from jetstan_agent.cli import _start_background as real_start_background
from jetstan_agent.config import ConfigError


@pytest.fixture(autouse=True)
def _inline_background_steps(mocker):
    """_run() launches its startup steps on daemon threads; run them inline
    here so assertions about them never race a thread. The real threaded
    helper is covered by its own tests below (real_start_background)."""
    mocker.patch("jetstan_agent.cli._start_background", side_effect=lambda name, target: target())


def test_background_step_does_not_block_the_caller() -> None:
    release = threading.Event()
    finished = threading.Event()

    def _slow_step() -> None:
        release.wait(timeout=5)
        finished.set()

    real_start_background("slow-step", _slow_step)  # must return while the step is still running

    assert not finished.is_set()
    release.set()
    assert finished.wait(timeout=5)


def test_background_step_failure_is_logged_not_raised(caplog) -> None:
    done = threading.Event()

    def _broken_step() -> None:
        try:
            raise RuntimeError("boom")
        finally:
            done.set()

    real_start_background("broken-step", _broken_step)

    assert done.wait(timeout=5)
    for _ in range(50):  # the log record lands just after the finally block
        if any("broken-step" in r.getMessage() for r in caplog.records):
            break
        threading.Event().wait(0.02)
    assert any("broken-step" in r.getMessage() for r in caplog.records)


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


def test_provision_subcommand_delegates_to_provision_module(mocker) -> None:
    """`provision` bypasses build_parser() entirely (see main()'s own
    comment) - this proves the dispatch, not provision.py's own argument
    handling, which test_provision.py already covers."""
    provision_main = mocker.patch("jetstan_agent.provision.main", return_value=0)

    result = main(["provision", "--batch", "MFG-20260807-L01", "--division", "PB"])

    assert result == 0
    provision_main.assert_called_once_with(["--batch", "MFG-20260807-L01", "--division", "PB"])


def test_run_returns_error_and_never_starts_agent_on_bad_config(mocker) -> None:
    mocker.patch("jetstan_agent.cli.MQTTConfig.from_env", side_effect=ConfigError("bad config"))
    pipeline = mocker.patch("jetstan_agent.cli._run_deployment_pipeline")
    agent_cls = mocker.patch("jetstan_agent.cli.JetstanAgent")

    assert _run() == 1
    pipeline.assert_not_called()
    agent_cls.assert_not_called()


def test_run_runs_deployment_pipeline_before_starting_the_agent(mocker) -> None:
    mocker.patch("jetstan_agent.cli.MQTTConfig.from_env", return_value="fake-config")
    pipeline = mocker.patch("jetstan_agent.cli._run_deployment_pipeline")
    agent_cls = mocker.patch("jetstan_agent.cli.JetstanAgent")

    assert _run() == 0
    pipeline.assert_called_once()
    agent_cls.assert_called_once_with(config="fake-config")
    agent_cls.return_value.run.assert_called_once()


def test_run_reconciles_docker_deployment_state_before_starting_the_agent(mocker) -> None:
    """Phase 2B: after a reboot, the Docker container state (if any) must
    be reconciled - same "best-effort, before the MQTT loop starts"
    convention as _run_deployment_pipeline, and independent of it."""
    mocker.patch("jetstan_agent.cli.MQTTConfig.from_env", return_value="fake-config")
    mocker.patch("jetstan_agent.cli._run_deployment_pipeline")
    reconcile = mocker.patch("jetstan_agent.cli.docker_updater.reconcile_on_startup")
    agent_cls = mocker.patch("jetstan_agent.cli.JetstanAgent")

    assert _run() == 0
    reconcile.assert_called_once()
    agent_cls.return_value.run.assert_called_once()


def test_run_never_starts_agent_when_reconcile_is_not_yet_called_on_bad_config(mocker) -> None:
    mocker.patch("jetstan_agent.cli.MQTTConfig.from_env", side_effect=ConfigError("bad config"))
    reconcile = mocker.patch("jetstan_agent.cli.docker_updater.reconcile_on_startup")

    assert _run() == 1
    reconcile.assert_not_called()


def test_deployment_pipeline_is_a_no_op_when_software_package_missing(mocker) -> None:
    from jetstan_agent.cli import _run_deployment_pipeline

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "software.deployment":
            raise ImportError("no module named software.deployment")
        return real_import(name, *args, **kwargs)

    mocker.patch("builtins.__import__", side_effect=fake_import)

    _run_deployment_pipeline()  # must not raise


def test_deployment_pipeline_delegates_to_run_deployment_dag(mocker) -> None:
    # Cross-package: only runs when `software` is installed alongside
    # jetstan_agent (true when running from the repo root env, which is
    # what jetstan-cli's jetstan_deploy.py test gate actually does) - a
    # jetstan-agent-only scoped dev loop skips this cleanly instead of
    # hard-failing on a package it was never meant to need standalone.
    pytest.importorskip(
        "software.deployment",
        reason="cross-package integration test - requires software installed alongside jetstan_agent",
    )
    from jetstan_agent.cli import _run_deployment_pipeline

    run_deployment_dag = mocker.patch("software.deployment.run_deployment_dag")

    _run_deployment_pipeline()

    run_deployment_dag.assert_called_once()
