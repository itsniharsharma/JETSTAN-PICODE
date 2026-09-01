"""Shared production/local configuration loading for the ``software`` package.

Every ``*/config.py`` in this package (``arduino_updates/config.py``,
``soc/config.py``) needs the exact same resolution order: real process
environment variables always win (never overridden), then the
production config file, then a local ``.env`` for developer convenience.

Why this needs to exist at all: ``jetstan-agent`` (systemd-launched)
gets ``/etc/jetstan/agent.env`` for free - systemd's own
``EnvironmentFile=`` injects those variables directly into its process
environment *before* Python even starts. A standalone invocation of
this package's own console script (``jetstan-ev test-motor``, run
directly from an operator's shell, even under ``sudo``) is a completely
separate process tree that systemd never touches - it inherits the
*operator's shell* environment, not the service unit's, so it never
sees those variables unless something in this package explicitly goes
and reads that same file itself. This module is that explicit read.

Deliberately does NOT import anything from ``jetstan_agent`` (see
``arduino_updates/provisioner.py``'s own docstring on why these two
packages never depend on each other) - ``PRODUCTION_ENV_FILE`` below is
independently defined here, the same way ``jetstan_agent/templates/
supervisor.py`` independently redefines the shared ``/var/lib/jetstan``
path rather than importing it from a package it can't rely on being
installed alongside it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Fixed, not configurable - jetstan_agent/installer.py's own ETC_DIR/
# ENV_FILE contract with itself, independently redefined here since
# software/ never imports jetstan_agent.
PRODUCTION_ENV_FILE = Path("/etc/jetstan/agent.env")

# Explicit path (software/.env), not a bare load_dotenv() relying on
# upward search from cwd - this module is two levels under the
# software/ project root regardless of the calling process's cwd.
_LOCAL_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_config_env() -> None:
    """Load configuration for this package's own console scripts.

    Real environment variables already set always win (``load_dotenv``'s
    own default: never overridden). ``/etc/jetstan/agent.env`` - the
    same file systemd's ``EnvironmentFile=`` already injects for the
    systemd-launched agent - is tried next, so a standalone invocation
    (``jetstan-ev test-motor`` from an operator's own shell) sees the
    identical production configuration the running agent does. A local
    ``software/.env`` is tried last, for developer convenience only.

    The production file is root-owned, mode 600 (see
    ``jetstan_agent/installer.py``'s ``_ensure_env_file``) and may hold
    MQTT credentials - a permission error reading it (this process isn't
    ``root``/``jetstan``) is expected and silently absorbed, never
    raised: whatever variables it would have supplied simply fall
    through to each config class's own documented defaults/validation,
    exactly as if the file didn't exist at all. Never logs the file's
    contents, only whether it could be read.
    """
    try:
        load_dotenv(PRODUCTION_ENV_FILE)
    except OSError:
        logger.debug(
            "Could not read %s (missing or permission denied) - continuing without it.",
            PRODUCTION_ENV_FILE,
        )

    load_dotenv(_LOCAL_ENV_FILE)
