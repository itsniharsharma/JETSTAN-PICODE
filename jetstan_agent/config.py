"""Runtime configuration for the Jetstan Agent.

All tunable values live here so no other module contains a hardcoded
constant. Non-secret values (host, port, topic, keepalive) have sane
defaults for HiveMQ Cloud. Secrets (username, password) have no default
and must be supplied via environment variables — they must never be
committed to source control.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Loads variables from a local .env file (if present) into the process
# environment for local development. Never overrides variables that are
# already set, so real deployments (systemd, CI) are unaffected. A no-op
# when no .env file exists, so this is always safe to call.
load_dotenv()

DEFAULT_PORT = 8883  # HiveMQ Cloud TLS port
DEFAULT_KEEPALIVE_SECONDS = 60
DEFAULT_TOPIC_UPDATE = "jetstan/demo/update"
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_UPDATE_MAX_ATTEMPTS = 6
DEFAULT_UPDATE_RETRY_DELAY_SECONDS = 20

_ENV_HOST = "MQTT_HOST"
_ENV_PORT = "MQTT_PORT"
_ENV_USERNAME = "MQTT_USERNAME"
_ENV_PASSWORD = "MQTT_PASSWORD"
_ENV_CLIENT_ID = "JETSTAN_MQTT_CLIENT_ID"
_ENV_TOPIC_UPDATE = "MQTT_TOPIC"
_ENV_LOG_LEVEL = "JETSTAN_LOG_LEVEL"
_ENV_UPDATE_MAX_ATTEMPTS = "JETSTAN_UPDATE_MAX_ATTEMPTS"
_ENV_UPDATE_RETRY_DELAY_SECONDS = "JETSTAN_UPDATE_RETRY_DELAY_SECONDS"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _default_client_id() -> str:
    """A per-machine-unique default client ID.

    Deliberately not a fixed string: two devices sharing one MQTT
    client_id is a real, already-hit failure mode - the broker
    disconnects whichever connected first the instant the second one
    connects (same behavior ``scripts/jetstan_deploy.py``'s one-shot
    publish had to work around). ``/etc/machine-id`` is systemd's own
    stable, unique-per-install identifier, present on every real
    deployment target; ``uuid.getnode()`` (MAC-address-derived) is a
    reasonable fallback for non-systemd dev environments where it's
    absent.
    """
    try:
        machine_id = Path("/etc/machine-id").read_text().strip()
    except OSError:
        machine_id = ""
    suffix = machine_id[:12] if machine_id else f"{uuid.getnode():012x}"
    return f"jetstan-{suffix}"


@dataclass(frozen=True)
class MQTTConfig:
    """Connection settings for the HiveMQ Cloud MQTT broker."""

    host: str
    port: int
    username: str
    password: str
    client_id: str
    keepalive_seconds: int
    topic_update: str

    @classmethod
    def from_env(cls) -> "MQTTConfig":
        """Build configuration from environment variables.

        Credentials are read from the environment (never hardcoded) so
        the same code runs unmodified across a developer's Raspberry Pi,
        CI, and future automotive targets — only the environment changes.
        """
        host = os.environ.get(_ENV_HOST)
        username = os.environ.get(_ENV_USERNAME)
        password = os.environ.get(_ENV_PASSWORD)

        missing = [
            name
            for name, value in (
                (_ENV_HOST, host),
                (_ENV_USERNAME, username),
                (_ENV_PASSWORD, password),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}"
            )

        return cls(
            host=host,
            port=int(os.environ.get(_ENV_PORT, DEFAULT_PORT)),
            username=username,
            password=password,
            client_id=os.environ.get(_ENV_CLIENT_ID) or _default_client_id(),
            keepalive_seconds=DEFAULT_KEEPALIVE_SECONDS,
            topic_update=os.environ.get(_ENV_TOPIC_UPDATE, DEFAULT_TOPIC_UPDATE),
        )


def get_log_level() -> str:
    """Return the configured log level name (e.g. ``"INFO"``, ``"DEBUG"``)."""
    return os.environ.get(_ENV_LOG_LEVEL, DEFAULT_LOG_LEVEL).upper()


def get_update_max_attempts() -> int:
    """Max pip-upgrade attempts per OTA push (see ``updater.apply_update``).

    Configurable rather than fixed: the default was tuned against this
    project's own home-network testing, not a moving vehicle's cellular
    connectivity, which sees longer and more frequent partitions.
    """
    return int(os.environ.get(_ENV_UPDATE_MAX_ATTEMPTS, DEFAULT_UPDATE_MAX_ATTEMPTS))


def get_update_retry_delay_seconds() -> int:
    """Delay between pip-upgrade retry attempts, in seconds."""
    return int(
        os.environ.get(_ENV_UPDATE_RETRY_DELAY_SECONDS, DEFAULT_UPDATE_RETRY_DELAY_SECONDS)
    )
