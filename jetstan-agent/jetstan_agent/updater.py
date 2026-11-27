"""Self-update: pull a new version from PyPI and restart into it.

The OTA delivery mechanism *is* the existing PyPI distribution channel:
"install the latest software" means ``pip install --upgrade``, and
"restart into it" means exiting so systemd's ``Restart=always`` relaunches
the unit, which re-imports whatever pip just wrote to the venv.

Rollback if the new version turns out to be bad is *not* handled here -
it can't be: this module is itself replaced by the same upgrade it just
applied, so any recovery logic living here would die along with a release
that breaks at import time. That job belongs to
``jetstan_agent/templates/supervisor.py``, a standalone file installed
outside this package's own upgrade path (see its docstring). This module's
job is narrower and safe to do from inside the package being upgraded:
record what version is about to be installed and what to fall back to
(:func:`_write_pending_update_marker`, called only after a successful
upgrade, once the real resulting version is known), and clear that record
once this process proves itself alive (:func:`mark_update_healthy`,
called from ``mqtt.py`` on first successful broker connection).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from jetstan_agent._atomic_write import atomic_write
from jetstan_agent.config import get_update_max_attempts, get_update_retry_delay_seconds

logger = logging.getLogger(__name__)

_PACKAGE_NAME = "jetstan-agent"
_PIP_TIMEOUT_SECONDS = 300

# Fixed, matching supervisor.py's own STATE_DIR/MARKER_PATH exactly - both
# sides of the rollback mechanism must agree on this path without either
# importing the other (this module can't import the standalone
# supervisor, and the supervisor deliberately can't import this package).
_STATE_DIR = Path("/var/lib/jetstan")
_UPDATE_MARKER_PATH = _STATE_DIR / "update_state.json"


def current_version() -> str | None:
    """Return the installed package version, or None if it can't be found."""
    try:
        return version(_PACKAGE_NAME)
    except PackageNotFoundError:
        return None


def apply_update(target_version: str | None) -> bool:
    """Upgrade the package via pip. Returns True if a restart is warranted.

    Idempotent against retained/duplicate MQTT messages: if the requested
    version matches what's already installed, this is a no-op.

    A freshly-published version can take a little while to show up in the
    package index (TestPyPI especially), so a single failed attempt isn't
    treated as final: retries with a fixed delay before giving up. This
    runs on a background thread (see message_router.py), so blocking here
    for a couple of minutes doesn't affect the MQTT connection.
    """
    installed = current_version()
    if target_version and target_version == installed:
        logger.info("Already running version %s; nothing to do.", target_version)
        return False

    package_spec = f"{_PACKAGE_NAME}=={target_version}" if target_version else _PACKAGE_NAME
    logger.info("Upgrading %s (currently %s)...", package_spec, installed)

    max_attempts = get_update_max_attempts()
    retry_delay_seconds = get_update_retry_delay_seconds()

    for attempt in range(1, max_attempts + 1):
        if _run_pip_upgrade(package_spec):
            logger.info("Upgrade to %s succeeded.", package_spec)
            # Re-check rather than trust target_version: covers the
            # unpinned-upgrade case (target_version=None, "just get
            # latest") the same as a pinned one, and confirms what
            # actually landed rather than assuming the request succeeded
            # exactly as asked.
            _write_pending_update_marker(previous_version=installed, target_version=current_version())
            return True

        if attempt < max_attempts:
            logger.warning(
                "Attempt %d/%d failed; retrying in %ds (package index may still be propagating)...",
                attempt,
                max_attempts,
                retry_delay_seconds,
            )
            time.sleep(retry_delay_seconds)

    logger.error("Upgrade to %s failed after %d attempts.", package_spec, max_attempts)
    return False


def _write_pending_update_marker(previous_version: str | None, target_version: str | None) -> None:
    """Record what's about to run and what to fall back to, for
    ``supervisor.py`` to read on the next boot.

    Best-effort: if this write fails, the update still proceeds (the
    upgrade already succeeded by the time this runs) - it just means the
    supervisor has nothing to compare against next boot, so a bad release
    would run unrecovered rather than auto-roll-back. Silent data loss
    here is a lesser risk than blocking a successful upgrade from
    restarting over a marker-file write failure.
    """
    if not target_version or not previous_version:
        # Can't build a meaningful rollback target without both ends -
        # nothing safe to record, so record nothing (supervisor treats a
        # missing/stale marker as "no pending update", not an error).
        return
    try:
        atomic_write(
            _UPDATE_MARKER_PATH,
            json.dumps(
                {
                    "target_version": target_version,
                    "previous_version": previous_version,
                    "attempts": 0,
                    "rollback_attempted": False,
                }
            ),
        )
    except OSError:
        logger.exception(
            "Failed to write pending-update marker; this update won't be "
            "auto-rolled-back if it turns out to be bad."
        )


def update_on_probation() -> bool:
    """True while a just-installed version hasn't yet proven itself (its
    pending-update marker still exists - see :func:`mark_update_healthy`).

    A version on probation must still reach MQTT before telling systemd
    it's ready, so a broken release keeps failing its start and
    supervisor.py rolls it back. A proven version doesn't: being offline
    is a normal state for a vehicle, not a failed start (see mqtt.py).
    """
    try:
        return _UPDATE_MARKER_PATH.exists()
    except OSError:
        return False


def mark_update_healthy() -> None:
    """Clear the pending-update marker: this boot has proven itself alive.

    Called on first successful MQTT connection (see ``mqtt.py``) - once
    that happens, this version is no longer a rollback candidate, even if
    it crashes later for an unrelated reason. Best-effort: a failure here
    just leaves the marker in place a little longer, not a correctness
    problem (the supervisor only acts on it up to a fixed attempt count).
    """
    try:
        _UPDATE_MARKER_PATH.unlink(missing_ok=True)
    except OSError:
        logger.exception("Failed to clear update marker.")
    else:
        logger.debug("Update marker cleared (this boot is healthy).")


def _run_pip_upgrade(package_spec: str) -> bool:
    """Run a single pip upgrade attempt. Returns True on success.

    ``--no-deps``: an OTA push must only ever change jetstan-agent's own
    code. Without it, `pip install --upgrade` re-resolves the *entire*
    dependency tree on every single push, whether or not this package's
    code even changed - a breaking release of a transitive dependency
    (paho-mqtt, etc.) could silently reach the fleet on a push that never
    touched application code at all. Dependency bumps are a deliberate,
    tested part of a normal jetstan-agent release instead (see
    pyproject.toml's exact pins and scripts/jetstan_deploy.py's test gate).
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
        logger.error("Upgrade attempt timed out after %ds.", _PIP_TIMEOUT_SECONDS)
        return False

    logger.debug("pip stdout: %s", result.stdout)
    if result.returncode != 0:
        logger.error("pip failed (exit %d): %s", result.returncode, result.stderr)
        return False

    return True


def trigger_restart() -> None:
    """Exit the process so systemd's Restart=always relaunches it.

    Deliberately abrupt: flushes logging handlers first, then terminates
    immediately without running further Python cleanup. A clean exit(0)
    still triggers a restart under Restart=always, which is what loads
    the newly installed code on the next launch.
    """
    logger.info("Restarting to load the updated version...")
    logging.shutdown()
    os._exit(0)
