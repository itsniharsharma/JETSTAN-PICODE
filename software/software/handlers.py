"""Your application's own MQTT command handlers.

``jetstan_agent.message_router`` automatically picks up ``CUSTOM_HANDLERS``
from this file and merges it in alongside its built-in commands
(hello/restart/heartbeat/ota.available) — no changes to ``jetstan_agent``
needed. Add a function per command, then list it below.

Example: sending {"type": "example.ping"} over MQTT will call
_handle_example_ping and log "Pong from /software!".
"""

from __future__ import annotations

import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)

CommandHandler = Callable[[dict[str, Any]], None]


def _handle_example_ping(command: dict[str, Any]) -> None:
    logger.info("Pong from /software!")


CUSTOM_HANDLERS: dict[str, CommandHandler] = {
    "example.ping": _handle_example_ping,
}
