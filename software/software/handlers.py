"""Your application's own MQTT command handlers.

``jetstan_agent.message_router`` automatically picks up ``CUSTOM_HANDLERS``
from this file and merges it in alongside its built-in commands
(hello/restart/heartbeat/ota.available) — no changes to ``jetstan_agent``
needed. Add a function per command, then list it below.

Example: sending {"type": "example.ping"} over MQTT will call
_handle_example_ping and log "Pong from /software!".

``software.available`` is the vehicle-software counterpart to
jetstan_agent's own built-in ``ota.available`` - published by
cloud-logics's ``POST /deploy`` (see
``cloud_logics/deployment_engine/adapters/mqtt_deployment_publisher.py``),
never by the agent's own release/self-update path. Handled entirely
here, not in ``jetstan_agent``, so the agent never needs to know
``jetstan_ev_software`` exists.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from software import updater
from software.deployment import run_deployment_dag

logger = logging.getLogger(__name__)

CommandHandler = Callable[[dict[str, Any]], None]


def _handle_example_ping(command: dict[str, Any]) -> None:
    logger.info("Pong from /software!")


def _handle_software_available(command: dict[str, Any]) -> None:
    logger.info("Vehicle software update available")
    target_version = command.get("version")
    logger.info("Version: %s", target_version)

    # apply_update() can take a while (pip install, possibly retried by
    # the caller); running it on its own thread keeps the MQTT network
    # loop (and its keepalive) unaffected while that plays out - same
    # reasoning as jetstan_agent/message_router.py's own
    # _handle_ota_available.
    threading.Thread(
        target=_apply_update_and_activate, args=(target_version,), daemon=True
    ).start()


def _apply_update_and_activate(target_version: str | None) -> None:
    if not updater.apply_update(target_version):
        return

    # Reuse the existing deployment DAG as "activation" - the same one
    # jetstan_agent/cli.py already runs after every OTA-triggered restart
    # (see software/deployment/pipeline.py). Never raises (run_deployment_dag's
    # own contract); a failed activation is reported, not crashed on.
    result = run_deployment_dag()
    if result.all_succeeded:
        logger.info("Vehicle software %s installed and activated.", target_version)
    else:
        logger.warning(
            "Vehicle software %s installed, but activation reported failures: %s",
            target_version,
            [o for o in result.outcomes if o.status != "success"],
        )


CUSTOM_HANDLERS: dict[str, CommandHandler] = {
    "example.ping": _handle_example_ping,
    "software.available": _handle_software_available,
}
