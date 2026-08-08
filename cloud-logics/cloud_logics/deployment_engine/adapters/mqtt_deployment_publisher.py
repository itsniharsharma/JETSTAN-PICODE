"""MQTT publisher - implements ``DeploymentPublisherPort``.

Publishes the *exact* ``{"type": "ota.available", "version": ...}``
message ``jetstan-cli/jetstan_cli/jetstan_deploy.py`` already publishes,
to the same topic, via the same one-shot ``paho.mqtt.publish.single()``
call (not a persistent connection) - "reuse the existing MQTT
architecture, do not redesign the agent" applied literally.
``jetstan_agent/message_router.py`` already knows how to handle this
exact message; this adapter sends nothing new.

This is also, deliberately, the full extent of what a deployment
actually does to devices today: every device subscribed to the topic
receives this message and decides for itself whether to apply it,
exactly as it already does for a push from ``jetstan_deploy.py``. The
device-selection step upstream (``PostgresDeviceSelector``) determines
who cloud-logics *believes* matched and records that as
``matched_device_count`` - it does not yet change which devices
actually receive or apply the message. Making the push itself
selective would mean the agent subscribing to a per-device or
per-filter topic, which is exactly "redesigning the agent" - explicitly
out of scope for this module. See this package's README for the
full reasoning and what a future module would need to add.
"""

from __future__ import annotations

import asyncio
import json
import logging

import paho.mqtt.publish as mqtt_publish

from cloud_logics.config.settings import MQTTConfig

logger = logging.getLogger(__name__)


class MqttDeploymentPublisher:
    def __init__(self, config: MQTTConfig) -> None:
        self._config = config

    async def publish(self, *, release_version: str) -> bool:
        return await asyncio.to_thread(self._publish_sync, release_version)

    def _publish_sync(self, release_version: str) -> bool:
        payload = json.dumps({"type": "ota.available", "version": release_version})
        try:
            mqtt_publish.single(
                self._config.topic,
                payload=payload,
                hostname=self._config.host,
                port=self._config.port,
                auth={"username": self._config.username, "password": self._config.password},
                tls={},  # default cert verification - matches jetstan_agent/mqtt.py's tls_set()
                # client_id intentionally left unset: paho auto-generates a
                # unique one-shot ID - reusing a fixed ID here would
                # disconnect any long-running connection using the same
                # one the instant this one-shot publish connects (see
                # jetstan_deploy.py's identical comment on its own
                # publish_ota_message()).
            )
        except Exception:  # noqa: BLE001 - a publish failure must become
            # a plain False (see ports.py's DeploymentPublisherPort
            # docstring), never an exception the engine has to interpret.
            logger.exception("MQTT publish failed for release %s.", release_version)
            return False
        return True
