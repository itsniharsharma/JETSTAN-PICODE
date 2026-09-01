"""Self-update: pull a new vehicle-software release from PyPI.

Mirrors ``jetstan_agent/updater.py``'s own pip-based upgrade pattern
(same ``--no-deps`` reasoning: a push must only ever change this
package's own code, never silently re-resolve numpy/onnxruntime/fastapi
on every push) - but scoped to ``jetstan_ev_software``, entirely
independent of jetstan-agent's own version and update cycle. Deliberately
no restart/rollback marker here: unlike jetstan_agent (which replaces its
own running process and must recover from a release that breaks at
import time), vehicle software has no long-running process of its own to
restart into - the existing deployment DAG
(``software/deployment/pipeline.py``, via ``run_deployment_dag()``) is
what "activates" a freshly installed version, run immediately after a
successful install (see ``handlers.py``'s ``_handle_software_available``).
"""

from __future__ import annotations

import logging
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version

logger = logging.getLogger(__name__)

_PACKAGE_NAME = "jetstan_ev_software"
_PIP_TIMEOUT_SECONDS = 300


def current_version() -> str | None:
    """Return the installed jetstan_ev_software version, or None if it can't be found."""
    try:
        return version(_PACKAGE_NAME)
    except PackageNotFoundError:
        return None


def apply_update(target_version: str | None) -> bool:
    """Install ``target_version`` via pip. Returns True if an install actually ran and succeeded.

    Idempotent against retained/duplicate MQTT messages: a no-op if the
    requested version is already installed - same contract as
    ``jetstan_agent.updater.apply_update``, for the same reason.
    """
    installed = current_version()
    if target_version and target_version == installed:
        logger.info("jetstan_ev_software already at %s; nothing to do.", target_version)
        return False

    package_spec = f"{_PACKAGE_NAME}=={target_version}" if target_version else _PACKAGE_NAME
    logger.info("Installing %s (currently %s)...", package_spec, installed)
    return _run_pip_install(package_spec)


def _run_pip_install(package_spec: str) -> bool:
    """Run a single pip install attempt. Returns True on success.

    ``--no-deps``: see this module's own docstring.
    """
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-input",
        "--no-deps",
        "--upgrade",
        package_spec,
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_PIP_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.error("Install attempt timed out after %ds.", _PIP_TIMEOUT_SECONDS)
        return False

    logger.debug("pip stdout: %s", result.stdout)
    if result.returncode != 0:
        logger.error("pip failed (exit %d): %s", result.returncode, result.stderr)
        return False

    return True
