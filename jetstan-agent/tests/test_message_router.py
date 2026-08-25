"""Tests for jetstan_agent.message_router."""

import builtins
import json
import logging

import pytest

from jetstan_agent import message_router
from jetstan_agent.message_router import (
    _apply_update_and_restart,
    _load_custom_handlers,
    route_message,
)


@pytest.fixture(autouse=True)
def _reset_update_lock():
    """_update_in_progress is module-level, shared across every test in
    this file - a test that leaves it held (e.g. by mocking
    threading.Thread entirely, so _apply_update_and_restart's own
    release() never runs) would otherwise silently break every test
    after it."""
    yield
    if message_router._update_in_progress.locked():
        message_router._update_in_progress.release()


@pytest.fixture(autouse=True)
def _reset_docker_deployment_lock():
    """Same reasoning as _reset_update_lock, for the independent Docker
    deployment lock."""
    yield
    if message_router._docker_deployment_in_progress.locked():
        message_router._docker_deployment_in_progress.release()


class _ImmediateThread:
    """Stand-in for threading.Thread that runs the target synchronously.

    Keeps tests going through the real route_message() -> spawn-a-thread
    path, without needing real concurrency or thread joins in a test.
    """

    def __init__(self, target, args=(), daemon=None) -> None:
        self._target = target
        self._args = args

    def start(self) -> None:
        self._target(*self._args)


def test_hello_command_is_logged(caplog) -> None:
    with caplog.at_level(logging.INFO):
        route_message(json.dumps({"type": "hello"}).encode())

    assert "Hello command received." in caplog.text


def test_restart_command_is_logged(caplog) -> None:
    with caplog.at_level(logging.INFO):
        route_message(json.dumps({"type": "restart"}).encode())

    assert "Restart command received." in caplog.text


def test_heartbeat_command_is_logged(caplog) -> None:
    with caplog.at_level(logging.INFO):
        route_message(json.dumps({"type": "heartbeat"}).encode())

    assert "Heartbeat requested." in caplog.text


def test_ota_available_logs_update_and_version(caplog, mocker) -> None:
    # Real threading here: this only checks the synchronous log lines that
    # happen before the background thread is even spawned.
    mocker.patch("jetstan_agent.message_router.updater.apply_update", return_value=False)

    with caplog.at_level(logging.INFO):
        route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    assert "OTA update available" in caplog.text
    assert "Version: 1.2.3" in caplog.text


def test_ota_available_spawns_a_background_thread(mocker) -> None:
    thread_cls = mocker.patch("jetstan_agent.message_router.threading.Thread")

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    thread_cls.assert_called_once_with(
        target=_apply_update_and_restart, args=("1.2.3",), daemon=True
    )
    thread_cls.return_value.start.assert_called_once()


def test_ota_available_applies_update_and_restarts_on_success(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    apply_update = mocker.patch(
        "jetstan_agent.message_router.updater.apply_update", return_value=True
    )
    trigger_restart = mocker.patch("jetstan_agent.message_router.updater.trigger_restart")

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    apply_update.assert_called_once_with("1.2.3")
    trigger_restart.assert_called_once()


def test_ota_available_does_not_restart_when_update_not_applied(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch("jetstan_agent.message_router.updater.apply_update", return_value=False)
    trigger_restart = mocker.patch("jetstan_agent.message_router.updater.trigger_restart")

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    trigger_restart.assert_not_called()


# --- concurrency guard: two ota.available messages must never trigger
# two concurrent pip upgrades against the same venv ---


def test_ota_available_ignores_a_second_message_while_an_update_is_in_progress(mocker, caplog) -> None:
    thread_cls = mocker.patch("jetstan_agent.message_router.threading.Thread")
    message_router._update_in_progress.acquire()  # simulate an update already running

    with caplog.at_level(logging.WARNING):
        route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    thread_cls.assert_not_called()
    assert "already in progress" in caplog.text


def test_ota_available_lock_is_released_after_a_completed_update(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch("jetstan_agent.message_router.updater.apply_update", return_value=False)

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    assert not message_router._update_in_progress.locked()


def test_ota_available_lock_is_released_even_when_apply_update_raises(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch(
        "jetstan_agent.message_router.updater.apply_update", side_effect=RuntimeError("boom")
    )

    with pytest.raises(RuntimeError):
        route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    assert not message_router._update_in_progress.locked()


def test_a_second_ota_available_is_accepted_once_the_first_attempt_finishes(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch("jetstan_agent.message_router.updater.apply_update", return_value=False)

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())
    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    assert message_router.updater.apply_update.call_count == 2


# --- software.docker_available: the new Phase 2B Docker deployment path ---


def test_software_docker_available_logs_details(caplog, mocker) -> None:
    mocker.patch("jetstan_agent.message_router.docker_updater.apply_deployment")

    with caplog.at_level(logging.INFO):
        route_message(
            json.dumps(
                {
                    "type": "software.docker_available",
                    "version": "0.1.12",
                    "image": "ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
                    "digest": "sha256:" + "ab" * 32,
                }
            ).encode()
        )

    assert "Docker vehicle software update available" in caplog.text
    assert "Version: 0.1.12" in caplog.text


def test_software_docker_available_spawns_a_background_thread(mocker) -> None:
    thread_cls = mocker.patch("jetstan_agent.message_router.threading.Thread")

    route_message(
        json.dumps(
            {
                "type": "software.docker_available",
                "version": "0.1.12",
                "image": "ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
                "digest": "sha256:" + "ab" * 32,
            }
        ).encode()
    )

    thread_cls.assert_called_once()
    assert thread_cls.call_args.kwargs["daemon"] is True
    thread_cls.return_value.start.assert_called_once()


def test_software_docker_available_calls_docker_updater(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    apply_deployment = mocker.patch("jetstan_agent.message_router.docker_updater.apply_deployment")

    route_message(
        json.dumps(
            {
                "type": "software.docker_available",
                "version": "0.1.12",
                "image": "ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
                "digest": "sha256:" + "ab" * 32,
            }
        ).encode()
    )

    apply_deployment.assert_called_once_with(
        image="ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
        version="0.1.12",
        digest="sha256:" + "ab" * 32,
    )


def test_software_docker_available_ignores_a_second_message_while_in_progress(mocker, caplog) -> None:
    thread_cls = mocker.patch("jetstan_agent.message_router.threading.Thread")
    message_router._docker_deployment_in_progress.acquire()

    with caplog.at_level(logging.WARNING):
        route_message(
            json.dumps(
                {"type": "software.docker_available", "version": "0.1.12", "image": "x", "digest": "y"}
            ).encode()
        )

    thread_cls.assert_not_called()
    assert "already in progress" in caplog.text


def test_software_docker_available_lock_is_released_after_completion(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch("jetstan_agent.message_router.docker_updater.apply_deployment")

    route_message(
        json.dumps(
            {"type": "software.docker_available", "version": "0.1.12", "image": "x", "digest": "y"}
        ).encode()
    )

    assert not message_router._docker_deployment_in_progress.locked()


def test_software_docker_available_lock_is_released_even_when_apply_deployment_raises(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch(
        "jetstan_agent.message_router.docker_updater.apply_deployment",
        side_effect=RuntimeError("boom"),
    )

    with pytest.raises(RuntimeError):
        route_message(
            json.dumps(
                {"type": "software.docker_available", "version": "0.1.12", "image": "x", "digest": "y"}
            ).encode()
        )

    assert not message_router._docker_deployment_in_progress.locked()


def test_software_docker_available_never_calls_the_pip_updater(mocker) -> None:
    """The regression this guards against: a Docker deployment must
    never fall through to jetstan_agent's own pip-based updater (agent
    self-update) or software.available's pip-based vehicle-software
    updater - it is an entirely independent code path."""
    mocker.patch("jetstan_agent.message_router.threading.Thread", _ImmediateThread)
    mocker.patch("jetstan_agent.message_router.docker_updater.apply_deployment")
    agent_apply_update = mocker.patch("jetstan_agent.message_router.updater.apply_update")

    route_message(
        json.dumps(
            {"type": "software.docker_available", "version": "0.1.12", "image": "x", "digest": "y"}
        ).encode()
    )

    agent_apply_update.assert_not_called()


def test_docker_deployment_lock_is_independent_of_the_agent_update_lock(mocker) -> None:
    """An agent self-update (ota.available) and a vehicle-software
    Docker deployment (software.docker_available) must be able to
    proceed concurrently - they are unrelated operations with unrelated
    locks."""
    thread_cls = mocker.patch("jetstan_agent.message_router.threading.Thread")
    message_router._update_in_progress.acquire()  # agent update "in progress"

    route_message(
        json.dumps(
            {"type": "software.docker_available", "version": "0.1.12", "image": "x", "digest": "y"}
        ).encode()
    )

    # Not blocked by the unrelated agent-update lock.
    thread_cls.assert_called_once()


def test_unknown_command_type_logs_warning(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        route_message(json.dumps({"type": "unknown.command"}).encode())

    assert "Unknown command type" in caplog.text


def test_invalid_json_does_not_raise(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        route_message(b"not valid json{{{")

    assert "invalid JSON" in caplog.text


def test_non_object_json_does_not_raise(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        route_message(json.dumps(["not", "an", "object"]).encode())

    assert "Expected a JSON object" in caplog.text


def test_custom_handler_from_software_package_is_routed(caplog) -> None:
    """software/handlers.py's CUSTOM_HANDLERS is merged in automatically."""
    # Cross-package: only meaningful when `software` is installed alongside
    # jetstan_agent (true when running from the repo root env, which is
    # what jetstan-cli's jetstan_deploy.py test gate actually does).
    pytest.importorskip(
        "software.handlers",
        reason="cross-package integration test - requires software installed alongside jetstan_agent",
    )
    with caplog.at_level(logging.INFO):
        route_message(json.dumps({"type": "example.ping"}).encode())

    assert "Pong from /software!" in caplog.text


def test_software_available_never_reaches_the_agents_own_updater(mocker) -> None:
    """The regression this test guards against: 'software.available' must
    route to software/handlers.py's own handler (via the existing
    CUSTOM_HANDLERS merge), never to jetstan_agent's built-in
    ota.available path - jetstan_agent.updater.apply_update (which
    upgrades jetstan-agent itself) must never fire for a vehicle-software
    deployment."""
    pytest.importorskip(
        "software.handlers",
        reason="cross-package integration test - requires software installed alongside jetstan_agent",
    )
    mocker.patch("software.handlers.threading.Thread", _ImmediateThread)
    agent_apply_update = mocker.patch("jetstan_agent.message_router.updater.apply_update")
    software_apply_update = mocker.patch(
        "software.handlers.updater.apply_update", return_value=False
    )

    route_message(json.dumps({"type": "software.available", "version": "0.0.2"}).encode())

    agent_apply_update.assert_not_called()
    software_apply_update.assert_called_once_with("0.0.2")


def test_load_custom_handlers_returns_empty_dict_when_software_missing(mocker) -> None:
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "software.handlers":
            raise ImportError("no module named software.handlers")
        return real_import(name, *args, **kwargs)

    mocker.patch("builtins.__import__", side_effect=fake_import)

    assert _load_custom_handlers() == {}
