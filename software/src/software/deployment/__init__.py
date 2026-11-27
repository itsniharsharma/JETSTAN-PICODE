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
import os
import threading
import time

from software.deployment.dag import DagResult, run_dag
from software.deployment.pipeline import build_pipeline

logger = logging.getLogger(__name__)

__all__ = ["run_deployment_dag", "run_deployment_dag_once"]

# Back-off for re-running an incomplete DAG (see _run_until_settled):
# starts at INITIAL, doubles per attempt, capped at MAX. Overridable per
# device via the environment (agent.env).
_ENV_RETRY_INITIAL_SECONDS = "DEPLOYMENT_RETRY_INITIAL_SECONDS"
_ENV_RETRY_MAX_SECONDS = "DEPLOYMENT_RETRY_MAX_SECONDS"
_DEFAULT_RETRY_INITIAL_SECONDS = 30.0
_DEFAULT_RETRY_MAX_SECONDS = 900.0

_worker_lock = threading.Lock()
_worker: threading.Thread | None = None

# The one task whose own outcome actually determines whether the vehicle
# runs what this release intends - see _log_activation_verdict below.
_FLASH_TASK_NAME = "verify_or_flash_arduino"
_BOOTSTRAP_TASK_NAME = "bootstrap_environment"
_VALIDATE_TASK_NAME = "validate_environment"
_TELEMETRY_TASK_NAME = "start_serial_telemetry"


def run_deployment_dag() -> None:
    """Start this project's deployment DAG on a background worker and
    return immediately. Never raises, never blocks.

    The agent calls this during start-up. Provisioning can legitimately
    take minutes (toolchain download on a slow link, first compile,
    flash) and can fail for reasons that fix themselves (no network yet,
    Arduino not plugged in yet) - none of which may delay the OTA agent's
    own start, or the update channel that would deliver a fix. So the DAG
    runs off the caller's thread, and an incomplete run is retried with a
    doubling back-off until every task succeeds (see _run_until_settled).
    Idempotent within a process: a second call while the worker is alive
    is a no-op.
    """
    global _worker
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            logger.info("Deployment worker already running; not starting another.")
            return
        _worker = threading.Thread(target=_run_until_settled, name="deployment-dag", daemon=True)
        _worker.start()


def _run_until_settled() -> None:
    delay = _retry_seconds(_ENV_RETRY_INITIAL_SECONDS, _DEFAULT_RETRY_INITIAL_SECONDS)
    ceiling = _retry_seconds(_ENV_RETRY_MAX_SECONDS, _DEFAULT_RETRY_MAX_SECONDS)
    attempt = 1
    while True:
        result = run_deployment_dag_once()
        if result.outcomes and result.all_succeeded:
            if attempt > 1:
                logger.info("Deployment DAG settled on attempt %d.", attempt)
            return
        logger.warning(
            "Deployment DAG attempt %d did not fully succeed; retrying in %ds.", attempt, int(delay)
        )
        time.sleep(delay)
        delay = min(delay * 2, ceiling)
        attempt += 1


def _retry_seconds(env_name: str, default: float) -> float:
    try:
        value = float(os.environ.get(env_name, default))
    except ValueError:
        return default
    return value if value > 0 else default


def run_deployment_dag_once() -> DagResult:
    """Run this project's deployment DAG once, synchronously. Never raises.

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
