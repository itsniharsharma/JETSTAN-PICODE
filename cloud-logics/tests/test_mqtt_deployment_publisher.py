"""Tests for cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.

``paho.mqtt.publish.single`` is mocked at the module boundary - no real
broker connection happens in this suite.
"""

from __future__ import annotations

import json

from cloud_logics.config.settings import MQTTConfig
from cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher import MqttDeploymentPublisher

_CONFIG = MQTTConfig(
    host="broker.example.com", port=8883, username="u", password="p", topic="jetstan/demo/update"
)


async def test_publishes_a_software_available_message_not_ota_available(mocker) -> None:
    """The regression this test guards against: a vehicle-software
    deployment must never publish 'ota.available', which
    jetstan_agent/message_router.py's built-in handler would interpret
    as 'upgrade jetstan-agent itself'. 'software.available' is routed
    entirely through software/handlers.py's CUSTOM_HANDLERS instead -
    jetstan_agent's own OTA handler never sees it."""
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    result = await MqttDeploymentPublisher(_CONFIG).publish(release_version="2.5.0")

    assert result is True
    publish_single.assert_called_once()
    call = publish_single.call_args
    assert call.args[0] == "jetstan/demo/update"
    payload = json.loads(call.kwargs["payload"])
    assert payload == {"type": "software.available", "version": "2.5.0"}
    assert payload["type"] != "ota.available"
    assert call.kwargs["hostname"] == "broker.example.com"
    assert call.kwargs["auth"] == {"username": "u", "password": "p"}


async def test_returns_false_without_raising_when_publish_fails(mocker) -> None:
    """A publish failure must become a plain False the engine can report
    as DeploymentResult.published, never an exception it has to
    interpret (see ports.py's DeploymentPublisherPort docstring)."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single",
        side_effect=ConnectionRefusedError("broker unreachable"),
    )

    result = await MqttDeploymentPublisher(_CONFIG).publish(release_version="2.5.0")

    assert result is False


async def test_does_not_reuse_a_fixed_client_id(mocker) -> None:
    """A fixed client_id would disconnect a long-running connection using
    the same one the instant this one-shot publish connects - same
    reasoning jetstan_deploy.py's own publish_ota_message() documents."""
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    await MqttDeploymentPublisher(_CONFIG).publish(release_version="2.5.0")

    assert "client_id" not in publish_single.call_args.kwargs
