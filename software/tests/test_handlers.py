"""Tests for software.handlers - the software.available update path."""

from __future__ import annotations

import logging

from software.handlers import (
    CUSTOM_HANDLERS,
    _handle_software_available,
    _install_and_restart,
    _restart_process,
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
        target=_install_and_restart, args=("0.0.2",), daemon=True
    )
    thread_cls.return_value.start.assert_called_once()


def test_install_and_restart_restarts_after_a_successful_install(mocker) -> None:
    apply_update = mocker.patch("software.handlers.updater.apply_update", return_value=True)
    restart = mocker.patch("software.handlers._restart_process")

    _install_and_restart("0.0.2")

    apply_update.assert_called_once_with("0.0.2")
    restart.assert_called_once()


def test_install_and_restart_does_not_restart_when_install_not_applied(mocker) -> None:
    """apply_update() returning False means the requested version is
    already installed (idempotent no-op) - nothing changed, so nothing
    needs a fresh process to pick up."""
    mocker.patch("software.handlers.updater.apply_update", return_value=False)
    restart = mocker.patch("software.handlers._restart_process")

    _install_and_restart("0.0.2")

    restart.assert_not_called()


def test_install_and_restart_logs_before_restarting(caplog, mocker) -> None:
    mocker.patch("software.handlers.updater.apply_update", return_value=True)
    mocker.patch("software.handlers._restart_process")

    with caplog.at_level(logging.INFO):
        _install_and_restart("0.0.2")

    assert "Vehicle software 0.0.2 installed; restarting jetstan-agent to activate it." in caplog.text


def test_restart_process_shuts_down_logging_and_exits(mocker) -> None:
    shutdown = mocker.patch("software.handlers.logging.shutdown")
    exit_mock = mocker.patch("software.handlers.os._exit")

    _restart_process()

    shutdown.assert_called_once()
    exit_mock.assert_called_once_with(0)


def test_software_available_end_to_end_installs_then_restarts(mocker) -> None:
    """Full path through the real (synchronous-for-testing) thread:
    receiving the MQTT command results in an install attempt followed by
    a process restart - activation itself happens on the next process
    start (jetstan_agent/cli.py's existing, unmodified startup hook),
    not in-process here. See software/handlers.py's own module docstring
    for why an in-process activation call would be unsafe."""
    mocker.patch("software.handlers.threading.Thread", _ImmediateThread)
    apply_update = mocker.patch("software.handlers.updater.apply_update", return_value=True)
    restart = mocker.patch("software.handlers._restart_process")

    _handle_software_available({"type": "software.available", "version": "0.0.2"})

    apply_update.assert_called_once_with("0.0.2")
    restart.assert_called_once()
