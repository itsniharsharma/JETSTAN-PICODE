"""Read-only environment checks used by the installer.

These only ever inspect the system — they never mutate anything — so
they're safe to run before the installer commits to any real changes.
"""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

_OS_RELEASE_PATH = Path("/etc/os-release")


def is_root() -> bool:
    """True if the current process is running as root (uid 0)."""
    return hasattr(os, "geteuid") and os.geteuid() == 0


def has_systemd() -> bool:
    """True if systemd appears to be the running init system."""
    return Path("/run/systemd/system").is_dir() and shutil.which("systemctl") is not None


def os_release_pretty_name() -> str:
    """Return PRETTY_NAME from /etc/os-release, for diagnostic display only."""
    if not _OS_RELEASE_PATH.is_file():
        return "unknown"

    for line in _OS_RELEASE_PATH.read_text().splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')

    return "unknown"


def architecture() -> str:
    """Return the machine architecture (e.g. 'aarch64'), for diagnostics only."""
    return platform.machine()
