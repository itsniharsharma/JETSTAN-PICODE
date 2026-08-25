"""Uninstaller entry point: removes the systemd service cleanly.

Configuration and persistent state are preserved by default (so a
reinstall doesn't lose credentials or device state); ``--purge-config``
and ``--purge-state`` opt into removing them explicitly.

Docker Engine (installed by ``installer.py``'s own ``_ensure_docker_installed``,
Phase 2C) is never touched here, under any flag combination - including
``--purge-state``, which removes everything else this project owns the
lifecycle of. Docker is shared host infrastructure this installer only
ever provisions, never something jetstan-agent owns exclusively: another
process on the same device may depend on it, and even when nothing else
does, silently uninstalling a whole container runtime as a side effect
of removing one systemd service is exactly the kind of surprising,
hard-to-reverse action this project avoids elsewhere (see this repo's
own installer.py docstring on rollback discipline, applied here in the
opposite direction - some things this project provisions are
deliberately *never* automatically un-provisioned).
"""

from __future__ import annotations

import argparse
import logging
import shutil
import subprocess
import sys
from pathlib import Path

from jetstan_agent.installer import (
    ENV_FILE,
    ETC_DIR,
    OPT_DIR,
    SERVICE_GROUP,
    SERVICE_NAME,
    SERVICE_USER,
    UNIT_PATH,
)
from jetstan_agent.logger import configure_logging

logger = logging.getLogger(__name__)

STATE_DIR = Path("/var/lib/jetstan")
CACHE_DIR = Path("/var/cache/jetstan")
RUNTIME_DIR = Path("/run/jetstan")
_SUBPROCESS_TIMEOUT_SECONDS = 60


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jetstan-agent-uninstall")
    parser.add_argument(
        "--purge-config",
        action="store_true",
        help=f"Also remove {ETC_DIR} (including saved MQTT credentials).",
    )
    parser.add_argument(
        "--purge-state",
        action="store_true",
        help=(
            f"Also remove {OPT_DIR}, {STATE_DIR}, {CACHE_DIR} and the "
            f"'{SERVICE_USER}' system account."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args = build_parser().parse_args(argv)

    _run(["systemctl", "stop", SERVICE_NAME], check=False)
    _run(["systemctl", "disable", SERVICE_NAME], check=False)

    if UNIT_PATH.exists():
        UNIT_PATH.unlink()
        logger.info("Removed %s.", UNIT_PATH)

    _run(["systemctl", "daemon-reload"], check=False)

    if args.purge_config and ETC_DIR.exists():
        shutil.rmtree(ETC_DIR, ignore_errors=True)
        logger.info("Removed %s.", ETC_DIR)
    elif ENV_FILE.exists():
        logger.info("Preserved configuration at %s.", ENV_FILE)

    if args.purge_state:
        for directory in (OPT_DIR, STATE_DIR, CACHE_DIR, RUNTIME_DIR):
            if directory.exists():
                shutil.rmtree(directory, ignore_errors=True)
                logger.info("Removed %s.", directory)

        _run(["userdel", SERVICE_USER], check=False)
        _run(["groupdel", SERVICE_GROUP], check=False)
        logger.info("Removed system account '%s'.", SERVICE_USER)
    else:
        logger.info("Preserved %s and the '%s' system account.", OPT_DIR, SERVICE_USER)

    logger.info("jetstan-agent uninstalled.")
    return 0


def _run(command: list[str], check: bool = True) -> subprocess.CompletedProcess:
    logger.debug("Running: %s", " ".join(command))
    return subprocess.run(
        command, capture_output=True, text=True, check=check, timeout=_SUBPROCESS_TIMEOUT_SECONDS
    )


if __name__ == "__main__":
    sys.exit(main())
