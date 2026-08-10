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

Install-then-restart, not install-then-activate-in-process: by the time
this handler runs, ``jetstan_agent`` (and this module) were already
imported once, at process startup - ``pip install --upgrade`` rewrites
files on disk, but Python never re-executes an already-cached module's
source just because the file underneath it changed. Calling
``run_deployment_dag()`` directly from here would run whatever compile/
flash/telemetry *logic* happened to be in memory from process start,
silently ignoring any change to that logic a new release shipped (a
firmware *content* change like ``motor_test.ino``'s speed default still
gets picked up either way, since that's read from disk fresh on every
call - but deployment *code* changes would not be). Restarting gets a
genuinely fresh interpreter for both; the existing
``jetstan_agent/cli.py::_run_deployment_pipeline()`` hook (unmodified,
already runs on every process start, before the MQTT loop) is what
actually activates the freshly-installed version - the same
restart-then-reactivate pattern jetstan_agent's own ``ota.available``
path already uses for itself (see ``jetstan_agent/updater.py``'s
``trigger_restart``). No jetstan_agent import needed for this: it's the
same already-running process calling ``os._exit()`` on itself: systemd's
own ``Restart=always`` (already configured for the jetstan-agent unit)
does the rest, and ``supervisor.py``'s rollback logic is a no-op here
since no update marker is written - that machinery is scoped
specifically to jetstan-agent's own version, not vehicle software.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable

from software import updater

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
        target=_install_and_restart, args=(target_version,), daemon=True
    ).start()


def _install_and_restart(target_version: str | None) -> None:
    if not updater.apply_update(target_version):
        return

    logger.info(
        "Vehicle software %s installed; restarting jetstan-agent to activate it.",
        target_version,
    )
    _restart_process()


def _restart_process() -> None:
    """Exit so systemd's Restart=always relaunches into the fresh install.

    Deliberately abrupt, mirroring jetstan_agent/updater.py's own
    trigger_restart(): flushes logging first, then terminates immediately
    without further Python cleanup.
    """
    logging.shutdown()
    os._exit(0)


CUSTOM_HANDLERS: dict[str, CommandHandler] = {
    "example.ping": _handle_example_ping,
    "software.available": _handle_software_available,
}
