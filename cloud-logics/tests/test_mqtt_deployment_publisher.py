"""Tests for cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.

``paho.mqtt.publish.single`` is mocked at the module boundary - no real
broker connection happens in this suite.
"""

from __future__ import annotations

import json

from cloud_logics.config.settings import MQTTConfig
from cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher import MqttDeploymentPublisher
from cloud_logics.deployment_engine.domain import (
    ARTIFACT_TYPE_DOCKER,
    ARTIFACT_TYPE_PYPI,
    ReleaseArtifact,
)

_CONFIG = MQTTConfig(
    host="broker.example.com", port=8883, username="u", password="p", topic="jetstan/demo/update"
)
_PYPI_ARTIFACT = ReleaseArtifact(version="2.5.0", artifact_type=ARTIFACT_TYPE_PYPI)
_DOCKER_ARTIFACT = ReleaseArtifact(
    version="0.1.12",
    artifact_type=ARTIFACT_TYPE_DOCKER,
    image="ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
    digest="sha256:" + "ab" * 32,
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

    result = await MqttDeploymentPublisher(_CONFIG).publish(artifact=_PYPI_ARTIFACT)

    assert result is True
    publish_single.assert_called_once()
    call = publish_single.call_args
    assert call.args[0] == "jetstan/demo/update"
    payload = json.loads(call.kwargs["payload"])
    assert payload == {"type": "software.available", "version": "2.5.0"}
    assert payload["type"] != "ota.available"
    assert call.kwargs["hostname"] == "broker.example.com"
    assert call.kwargs["auth"] == {"username": "u", "password": "p"}


async def test_pypi_payload_has_no_image_or_digest_fields(mocker) -> None:
    """The PyPI message shape is byte-for-byte unchanged from before
    Phase 2B - exactly two keys, never widened just because the port
    now carries a full ReleaseArtifact."""
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    await MqttDeploymentPublisher(_CONFIG).publish(artifact=_PYPI_ARTIFACT)

    payload = json.loads(publish_single.call_args.kwargs["payload"])
    assert set(payload.keys()) == {"type", "version"}


async def test_publishes_a_software_docker_available_message_with_image_and_digest(mocker) -> None:
    """The new Phase 2B message type and exact payload shape - the
    Agent must never trust a mutable tag alone, so the digest is always
    present alongside the image and version."""
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    result = await MqttDeploymentPublisher(_CONFIG).publish(artifact=_DOCKER_ARTIFACT)

    assert result is True
    payload = json.loads(publish_single.call_args.kwargs["payload"])
    assert payload == {
        "type": "software.docker_available",
        "version": "0.1.12",
        "image": "ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
        "digest": "sha256:" + "ab" * 32,
    }
    assert payload["type"] not in ("software.available", "ota.available")


async def test_docker_message_uses_the_same_topic_as_pypi(mocker) -> None:
    """No second broker, no second topic - both artifact types publish
    to the exact same configured MQTT_TOPIC."""
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    await MqttDeploymentPublisher(_CONFIG).publish(artifact=_DOCKER_ARTIFACT)

    assert publish_single.call_args.args[0] == "jetstan/demo/update"


async def test_returns_false_without_raising_when_publish_fails(mocker) -> None:
    """A publish failure must become a plain False the engine can report
    as DeploymentResult.published, never an exception it has to
    interpret (see ports.py's DeploymentPublisherPort docstring)."""
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single",
        side_effect=ConnectionRefusedError("broker unreachable"),
    )

    result = await MqttDeploymentPublisher(_CONFIG).publish(artifact=_PYPI_ARTIFACT)

    assert result is False


async def test_does_not_reuse_a_fixed_client_id(mocker) -> None:
    """A fixed client_id would disconnect a long-running connection using
    the same one the instant this one-shot publish connects - same
    reasoning jetstan_deploy.py's own publish_ota_message() documents."""
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    await MqttDeploymentPublisher(_CONFIG).publish(artifact=_PYPI_ARTIFACT)

    assert "client_id" not in publish_single.call_args.kwargs
