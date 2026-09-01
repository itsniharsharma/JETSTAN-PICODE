"""Generic post-update deployment pipeline: what ``jetstan_agent`` runs after
every OTA-triggered restart, before it starts the MQTT loop.

This package (``dag.py``) has no idea what a "board" or "Arduino" is -
that knowledge lives entirely in ``pipeline.py``, which registers the
concrete tasks. Adding new hardware later (a custom PCB, say) means
adding tasks to ``pipeline.py``; this entrypoint and ``dag.py`` never
change.
"""

from __future__ import annotations

import logging

from software.deployment.dag import DagResult, run_dag
from software.deployment.pipeline import build_pipeline

logger = logging.getLogger(__name__)

__all__ = ["run_deployment_dag"]

# The one task whose own outcome actually determines whether the vehicle
# runs what this release intends - see _log_activation_verdict below.
_FLASH_TASK_NAME = "verify_or_flash_arduino"
_BOOTSTRAP_TASK_NAME = "bootstrap_environment"
_VALIDATE_TASK_NAME = "validate_environment"
_TELEMETRY_TASK_NAME = "start_serial_telemetry"


def run_deployment_dag() -> DagResult:
    """Run this project's deployment DAG. Never raises.

    Mirrors the exact contract
    :func:`software.arduino_updates.sync_firmware_safe` already
    established: a bug in a task, or in the DAG engine itself, must
    never prevent the OTA agent from starting and connecting to MQTT.
    """
    logger.info("Vehicle state: BOOTING")
    try:
        result = run_dag(build_pipeline())
    except Exception:  # noqa: BLE001 - intentional: see docstring
        logger.exception("Deployment DAG failed unexpectedly.")
        logger.error("Vehicle software activation FAILED: deployment DAG raised unexpectedly.")
        logger.error("Vehicle state: NOT_READY")
        return DagResult(outcomes=[])

    _log_activation_verdict(result)
    _log_vehicle_state_summary(result)
    return result


def _log_activation_verdict(result: DagResult) -> None:
    """One honest, final line - never "activated" merely because no task
    raised an exception. Keyed specifically off verify_or_flash_arduino's
    own outcome, since that is the one physical step that determines
    whether the board actually runs what this release intends: a
    "success" status there already means either a real, verified flash or
    a skip that was itself confirmed against the board (see
    arduino_updates/__init__.py's check_and_flash) - either is a
    legitimate, honest "activated". A "failed" or dependency-"skipped"
    status there means it is not, regardless of what any other task did.
    """
    outcomes_by_name = {outcome.name: outcome for outcome in result.outcomes}
    flash_outcome = outcomes_by_name.get(_FLASH_TASK_NAME)

    if flash_outcome is None:
        logger.error("Vehicle software activation FAILED: flash task did not run at all.")
        return
    if flash_outcome.status != "success":
        logger.error("Vehicle software activation FAILED: %s", flash_outcome.detail)
        return

    logger.info("Vehicle software activation: %s", flash_outcome.detail)


def _log_vehicle_state_summary(result: DagResult) -> None:
    """A single, greppable block of state-transition lines summarizing
    what this boot's deployment DAG actually did - see Part 18 of this
    project's own architecture audit: an operator (or a future audit)
    must never have to reconstruct vehicle readiness from generic,
    scattered per-task log lines.

    Deliberately never claims to know the Arduino's live safety state
    (SAFE/ARMED/RUNNING) here - that's only ever observed by
    ``serial_telemetry.py``'s own background thread, asynchronously,
    from the board's own ``STATE:`` reports (see that module's docstring)
    and is logged there, at the moment it's actually known. Claiming a
    state here that hasn't been confirmed on-board would be exactly the
    kind of invented, uncategorized claim this project's own audit
    process explicitly rejects.
    """
    outcomes_by_name = {outcome.name: outcome for outcome in result.outcomes}

    def _verdict(name: str) -> str:
        outcome = outcomes_by_name.get(name)
        if outcome is None:
            return "DID NOT RUN"
        if outcome.status == "success":
            return f"PASS ({outcome.detail})" if outcome.detail else "PASS"
        return f"{outcome.status.upper()} ({outcome.detail})" if outcome.detail else outcome.status.upper()

    logger.info("Environment bootstrap: %s", _verdict(_BOOTSTRAP_TASK_NAME))
    logger.info("Environment validation: %s", _verdict(_VALIDATE_TASK_NAME))
    logger.info("Arduino firmware: %s", _verdict(_FLASH_TASK_NAME))
    logger.info("Telemetry: %s", _verdict(_TELEMETRY_TASK_NAME))

    flash_outcome = outcomes_by_name.get(_FLASH_TASK_NAME)
    ready = flash_outcome is not None and flash_outcome.status == "success"
    logger.info("Vehicle state: %s", "READY" if ready else "NOT_READY")
