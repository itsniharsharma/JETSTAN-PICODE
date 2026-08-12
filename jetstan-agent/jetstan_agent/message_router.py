"""Routes parsed MQTT command payloads to the appropriate handler.

Keeps command semantics entirely out of ``mqtt.py``: that module only
ever deals with raw ``(topic, payload)`` bytes. ``agent.py`` hands the
raw payload to :func:`route_message` once received. Adding a new
command later means adding one handler function and one entry in
``_HANDLERS`` — nothing else in the agent needs to change.

Application-specific commands live in the top-level ``software/``
package, not here — this file stays fixed OTA plumbing. If ``software``
defines a ``CUSTOM_HANDLERS`` dict, it's merged in automatically; if
``software`` doesn't exist yet (or has nothing to add), that's a no-op,
so this module works standalone either way.
"""

from __future__ import annotations

import json
import logging
import threading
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
    handler = _HANDLERS.get(command_type) if isinstance(command_type, str) else None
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


# Guards against two "ota.available" messages (a genuine duplicate
# delivery, or an operator/script re-publishing by mistake) triggering
# two concurrent `pip install --upgrade` runs against the same venv.
# apply_update()'s own idempotency check ("already this version, no-op")
# reads current_version() at call time - it cannot see a sibling call
# that started moments earlier and hasn't finished installing yet, so a
# second, unguarded call could genuinely race the first. A lock (not a
# plain flag) is deliberate: acquire(blocking=False) is atomic, where a
# plain bool read-then-set is not.
_update_in_progress = threading.Lock()


def _handle_ota_available(command: dict[str, Any]) -> None:
    logger.info("OTA update available")
    version = command.get("version")
    logger.info("Version: %s", version)

    if not _update_in_progress.acquire(blocking=False):
        logger.warning(
            "An OTA update is already in progress; ignoring overlapping "
            "'ota.available' message for version %s.",
            version,
        )
        return

    # apply_update() retries for minutes if the index hasn't propagated yet;
    # running it on its own thread keeps the MQTT network loop (and its
    # keepalive) unaffected while that plays out.
    threading.Thread(target=_apply_update_and_restart, args=(version,), daemon=True).start()


def _apply_update_and_restart(version: str | None) -> None:
    try:
        if updater.apply_update(version):
            updater.trigger_restart()
    finally:
        # Unreachable on the trigger_restart() path - os._exit() there
        # terminates the process before this runs, but that's fine: the
        # lock (and this whole process) ceases to exist together, and the
        # next boot starts with a fresh, unlocked one.
        _update_in_progress.release()


def _load_custom_handlers() -> dict[str, CommandHandler]:
    """Load application-specific handlers from the top-level ``software`` package.

    Returns an empty dict if ``software`` doesn't exist or doesn't define
    ``CUSTOM_HANDLERS`` — the OTA plumbing must keep working even before
    any application code has been written.
    """
    try:
        from software.handlers import CUSTOM_HANDLERS
    except ImportError:
        return {}

    return CUSTOM_HANDLERS


_HANDLERS: dict[str, CommandHandler] = {
    "hello": _handle_hello,
    "restart": _handle_restart,
    "heartbeat": _handle_heartbeat,
    "ota.available": _handle_ota_available,
    **_load_custom_handlers(),
}
