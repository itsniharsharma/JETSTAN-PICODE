"""Agent lifecycle: wires MQTT to message routing and keeps the process alive.

This is the composition point. Incoming payloads are handed to
``message_router`` for command dispatch; future OTA logic (downloads,
installs) is added there, not here or in ``mqtt.py``.
"""

from __future__ import annotations

import logging

from jetstan_agent.config import MQTTConfig
from jetstan_agent.message_router import route_message
from jetstan_agent.mqtt import MQTTClient

logger = logging.getLogger(__name__)


class JetstanAgent:
    """Top-level OTA agent process."""

    def __init__(self, config: MQTTConfig) -> None:
        self._config = config
        self._mqtt_client = MQTTClient(config=config, on_message=self._handle_message)

    def run(self) -> None:
        """Start the agent and block until interrupted."""
        logger.info("Jetstan Agent starting.")
        try:
            self._mqtt_client.run_forever()
        except KeyboardInterrupt:
            logger.info("Shutdown requested.")
        finally:
            self._mqtt_client.disconnect()
            logger.info("Jetstan Agent stopped.")

    def _handle_message(self, topic: str, payload: bytes) -> None:
        """Handle an incoming MQTT message by routing it to a command handler."""
        logger.debug("Message received on '%s'.", topic)
        route_message(payload)
