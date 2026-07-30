"""Runtime installation of /software's own optional Python dependencies.

``jetstan_agent``'s OTA channel deliberately never installs new *system*
packages over MQTT (see ``arduino_updates/compiler.py``'s docstring and
TECHNICAL.md Sec 6.5 - a remote message must never be able to grant
itself new privileged tooling). A pure-Python library that only one of
this project's own optional features needs - here, ``pyserial``, for
reading real sensor telemetry back from the Arduino - is a different
case: it needs no elevated privileges, and pip already has write access
to the venv (the same access self-upgrade itself already relies on).
Installing it as a DAG task, on-device, means turning the feature on
fleet-wide is still just an env-var + restart, with no manual per-device
SSH session to install a library by hand.
"""

from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys

logger = logging.getLogger(__name__)

# Exact pin, not a range - same reasoning as every dependency in
# pyproject.toml: a device should only ever pick up a version that's
# actually been tested, never whatever happens to be newest on install day.
PYSERIAL_REQUIREMENT = "pyserial==3.5"
_PYSERIAL_IMPORT_NAME = "serial"
_INSTALL_TIMEOUT_SECONDS = 120


class DependencyInstallError(RuntimeError):
    """A required Python package could not be installed or imported."""


def ensure_pyserial_installed() -> None:
    """Install ``pyserial`` into the current interpreter's environment, if missing.

    No-ops (no subprocess at all) once it's already importable - the
    common case on every restart after the first. Raises
    :class:`DependencyInstallError` if the install itself fails or times
    out, or if pip reports success but the package still isn't importable.
    """
    if _is_importable(_PYSERIAL_IMPORT_NAME):
        return

    logger.info("pyserial not found; installing %s ...", PYSERIAL_REQUIREMENT)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-input", PYSERIAL_REQUIREMENT],
            capture_output=True,
            text=True,
            timeout=_INSTALL_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DependencyInstallError(
            f"pip install {PYSERIAL_REQUIREMENT} did not finish within "
            f"{_INSTALL_TIMEOUT_SECONDS}s."
        ) from exc

    if result.returncode != 0:
        raise DependencyInstallError(
            f"pip install {PYSERIAL_REQUIREMENT} failed: {result.stderr.strip()}"
        )

    importlib.invalidate_caches()
    if not _is_importable(_PYSERIAL_IMPORT_NAME):
        raise DependencyInstallError(
            f"pip reported success but '{_PYSERIAL_IMPORT_NAME}' is still not importable."
        )
    logger.info("pyserial installed successfully.")


def _is_importable(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None
