"""Self-update: pull a new version from PyPI and restart into it.

The OTA delivery mechanism *is* the existing PyPI distribution channel:
"install the latest software" means ``pip install --upgrade``, and
"restart into it" means exiting so systemd's ``Restart=always`` relaunches
the unit, which re-imports whatever pip just wrote to the venv. No custom
download/extract/rollback machinery is needed on top of that.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from importlib.metadata import PackageNotFoundError, version

logger = logging.getLogger(__name__)

_PACKAGE_NAME = "jetstan-agent"
_PIP_TIMEOUT_SECONDS = 300
_MAX_ATTEMPTS = 6
_RETRY_DELAY_SECONDS = 20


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

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if _run_pip_upgrade(package_spec):
            logger.info("Upgrade to %s succeeded.", package_spec)
            return True

        if attempt < _MAX_ATTEMPTS:
            logger.warning(
                "Attempt %d/%d failed; retrying in %ds (package index may still be propagating)...",
                attempt,
                _MAX_ATTEMPTS,
                _RETRY_DELAY_SECONDS,
            )
            time.sleep(_RETRY_DELAY_SECONDS)

    logger.error("Upgrade to %s failed after %d attempts.", package_spec, _MAX_ATTEMPTS)
    return False


def _run_pip_upgrade(package_spec: str) -> bool:
    """Run a single pip upgrade attempt. Returns True on success."""
    command = [sys.executable, "-m", "pip", "install", "--no-input", "--upgrade", package_spec]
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
