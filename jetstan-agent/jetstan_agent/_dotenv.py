"""Shared local-``.env`` loading for jetstan-agent's own modules.

Both ``config.py`` and ``control_plane_client.py`` need
``jetstan-agent/.env`` loaded for local development - each calls this at
its own module import time, deliberately, so either module works
correctly when imported directly, regardless of what else has (or
hasn't) been imported first (e.g. ``jetstan-cli``'s
``jetstan_deploy.py`` imports ``config.py`` directly, independent of any
particular import order).
"""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

# Anchored to this package's own directory, not a bare load_dotenv()
# relying on upward search from cwd: callers are one level under
# jetstan-agent/jetstan_agent/, regardless of the calling process's cwd.
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_local_env() -> None:
    """Load ``jetstan-agent/.env`` into the process environment, if present.

    Never overrides a variable that's already set (a real deployment's
    systemd ``EnvironmentFile=`` already populates the environment), and
    is a no-op if the file doesn't exist - always safe to call.
    """
    load_dotenv(_ENV_PATH)
