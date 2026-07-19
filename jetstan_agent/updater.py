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
from importlib.metadata import PackageNotFoundError, version

logger = logging.getLogger(__name__)

_PACKAGE_NAME = "jetstan-agent"
_PIP_TIMEOUT_SECONDS = 300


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
    """
    installed = current_version()
    if target_version and target_version == installed:
        logger.info("Already running version %s; nothing to do.", target_version)
        return False

    package_spec = f"{_PACKAGE_NAME}=={target_version}" if target_version else _PACKAGE_NAME
    command = [sys.executable, "-m", "pip", "install", "--upgrade", package_spec]

    logger.info("Upgrading %s (currently %s)...", package_spec, installed)
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_PIP_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.error("Upgrade timed out after %ds.", _PIP_TIMEOUT_SECONDS)
        return False

    logger.debug("pip stdout: %s", result.stdout)
    if result.returncode != 0:
        logger.error("Upgrade failed (exit %d): %s", result.returncode, result.stderr)
        return False

    logger.info("Upgrade to %s succeeded.", package_spec)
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
