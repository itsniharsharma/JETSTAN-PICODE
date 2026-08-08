"""Runtime configuration for the ``jetstan`` command.

Mirrors ``jetstan_agent/config.py``'s own established pattern (env
vars only, anchored ``.env`` loading, no hardcoded values, fail with a
clear error rather than a silent default) - this repo's convention,
not a new one.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Loads variables from jetstan-cli/.env (if present) into the process
# environment for local development. Anchored to __file__, not a bare
# load_dotenv() relying on upward search from cwd, for the same reason
# jetstan_agent/config.py anchors its own: this module is one level
# under the jetstan-cli/ project root regardless of where the calling
# process's cwd happens to be. Never overrides variables already set,
# so a real install (env vars set by whatever's running it) is
# unaffected. A no-op when no .env file exists, so this is always safe
# to call.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

_ENV_API = "JETSTAN_API"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def get_api_base_url() -> str:
    """The Control Plane's base URL - required, never hardcoded.

    No default value: a CLI that silently falls back to some baked-in
    local URL when ``JETSTAN_API`` is unset would just be a hardcoded
    URL one layer removed, and would fail confusingly against a real
    deployment instead of failing clearly here.
    """
    url = os.environ.get(_ENV_API)
    if not url:
        raise ConfigError(
            f"Missing required environment variable: {_ENV_API} "
            f"(e.g. {_ENV_API}=http://127.0.0.1:8123 in jetstan-cli/.env)"
        )
    return url.rstrip("/")
