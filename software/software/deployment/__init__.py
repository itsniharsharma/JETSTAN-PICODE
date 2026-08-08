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


def run_deployment_dag() -> DagResult:
    """Run this project's deployment DAG. Never raises.

    Mirrors the exact contract
    :func:`software.arduino_updates.sync_firmware_safe` already
    established: a bug in a task, or in the DAG engine itself, must
    never prevent the OTA agent from starting and connecting to MQTT.
    """
    try:
        return run_dag(build_pipeline())
    except Exception:  # noqa: BLE001 - intentional: see docstring
        logger.exception("Deployment DAG failed unexpectedly.")
        return DagResult(outcomes=[])
