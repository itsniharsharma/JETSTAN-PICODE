"""Tests for jetstan_agent.message_router."""

import json
import logging

from jetstan_agent.message_router import route_message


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
    mocker.patch("jetstan_agent.message_router.updater.apply_update", return_value=False)

    with caplog.at_level(logging.INFO):
        route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    assert "OTA update available" in caplog.text
    assert "Version: 1.2.3" in caplog.text


def test_ota_available_applies_update_and_restarts_on_success(mocker) -> None:
    apply_update = mocker.patch(
        "jetstan_agent.message_router.updater.apply_update", return_value=True
    )
    trigger_restart = mocker.patch("jetstan_agent.message_router.updater.trigger_restart")

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    apply_update.assert_called_once_with("1.2.3")
    trigger_restart.assert_called_once()


def test_ota_available_does_not_restart_when_update_not_applied(mocker) -> None:
    mocker.patch("jetstan_agent.message_router.updater.apply_update", return_value=False)
    trigger_restart = mocker.patch("jetstan_agent.message_router.updater.trigger_restart")

    route_message(json.dumps({"type": "ota.available", "version": "1.2.3"}).encode())

    trigger_restart.assert_not_called()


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
