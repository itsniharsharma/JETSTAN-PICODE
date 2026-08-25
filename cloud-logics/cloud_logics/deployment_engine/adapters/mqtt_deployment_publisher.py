"""MQTT publisher - implements ``DeploymentPublisherPort``.

Publishes one of two message shapes, chosen by ``artifact.artifact_type``:

- PyPI: ``{"type": "software.available", "version": ...}`` - byte-for-byte
  unchanged from before Phase 2B. Deliberately distinct from
  ``{"type": "ota.available", ...}`` (``jetstan-cli/jetstan_cli/jetstan_deploy.py``'s
  own agent-self-update trigger, published via a separate path entirely -
  see ``api/deploy.py``'s own module comment). Conflating the two would
  mean a `jetstan deploy` push gets interpreted by
  ``jetstan_agent/message_router.py``'s built-in ``ota.available`` handler
  as "upgrade jetstan-agent itself," which is never what this endpoint
  means. ``software.available`` is handled entirely by
  ``software/handlers.py``'s ``CUSTOM_HANDLERS`` - ``jetstan_agent`` never
  needs to know this message type exists.

- Docker: ``{"type": "software.docker_available", "version": ...,
  "image": ..., "digest": ...}`` - a new, equally distinct message type
  (Phase 2B), handled by a *built-in* ``jetstan_agent/message_router.py``
  handler (not the optional ``software`` package's ``CUSTOM_HANDLERS`` -
  a Docker-based vehicle never needs that package installed at all). The
  digest is always included: jetstan-agent's own Docker updater treats it
  as the deployment's actual security/integrity identity, never trusting
  the mutable ``:<version>`` tag alone (see
  ``jetstan_agent/docker_updater.py``'s own docstring).

This adapter reuses the same one-shot ``paho.mqtt.publish.single()``
call (not a persistent connection) jetstan_deploy.py's own OTA trigger
already uses - "reuse the existing MQTT architecture, do not redesign
the agent" applied literally, just for two different message types now
instead of one.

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
from cloud_logics.deployment_engine.domain import ARTIFACT_TYPE_DOCKER, ReleaseArtifact

logger = logging.getLogger(__name__)


def _build_payload(artifact: ReleaseArtifact) -> dict:
    if artifact.artifact_type == ARTIFACT_TYPE_DOCKER:
        return {
            "type": "software.docker_available",
            "version": artifact.version,
            "image": artifact.image,
            "digest": artifact.digest,
        }
    # PyPI (or any future artifact type with no distinct message shape
    # of its own yet) - the original, untouched message.
    return {"type": "software.available", "version": artifact.version}


class MqttDeploymentPublisher:
    def __init__(self, config: MQTTConfig) -> None:
        self._config = config

    async def publish(self, *, artifact: ReleaseArtifact) -> bool:
        return await asyncio.to_thread(self._publish_sync, artifact)

    def _publish_sync(self, artifact: ReleaseArtifact) -> bool:
        payload = json.dumps(_build_payload(artifact))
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
            logger.exception(
                "MQTT publish failed for %s release %s.", artifact.artifact_type, artifact.version
            )
            return False
        return True
