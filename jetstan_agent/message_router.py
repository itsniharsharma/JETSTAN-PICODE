"""Routes parsed MQTT command payloads to the appropriate handler.

Keeps command semantics entirely out of ``mqtt.py``: that module only
ever deals with raw ``(topic, payload)`` bytes. ``agent.py`` hands the
raw payload to :func:`route_message` once received. Adding a new
command later means adding one handler function and one entry in
``_HANDLERS`` — nothing else in the agent needs to change.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from jetstan_agent import updater

logger = logging.getLogger(__name__)

CommandHandler = Callable[[dict[str, Any]], None]


def route_message(payload: bytes) -> None:
    """Parse a JSON MQTT payload and dispatch it based on its "type" field.

    Never raises: invalid JSON, a non-object payload, or an unrecognized
    command type is logged and swallowed, so a single bad message can
    never crash the agent.
    """
    command = _parse_payload(payload)
    if command is None:
        return

    command_type = command.get("type")
    handler = _HANDLERS.get(command_type)
    if handler is None:
        logger.warning("Unknown command type: %r", command_type)
        return

    handler(command)


def _parse_payload(payload: bytes) -> dict[str, Any] | None:
    """Decode ``payload`` as a JSON object, or return None if it isn't one."""
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        logger.warning("Received invalid JSON payload: %r", payload)
        return None

    if not isinstance(data, dict):
        logger.warning("Expected a JSON object, got: %r", data)
        return None

    return data


def _handle_hello(command: dict[str, Any]) -> None:
    logger.info("Hello command received.")


def _handle_restart(command: dict[str, Any]) -> None:
    logger.info("Restart command received.")


def _handle_heartbeat(command: dict[str, Any]) -> None:
    logger.info("Heartbeat requested.")


def _handle_ota_available(command: dict[str, Any]) -> None:
    logger.info("OTA update available")
    version = command.get("version")
    logger.info("Version: %s", version)

    if updater.apply_update(version):
        updater.trigger_restart()


_HANDLERS: dict[str, CommandHandler] = {
    "hello": _handle_hello,
    "restart": _handle_restart,
    "heartbeat": _handle_heartbeat,
    "ota.available": _handle_ota_available,
}
