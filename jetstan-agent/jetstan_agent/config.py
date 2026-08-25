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

from jetstan_agent._dotenv import load_local_env

# See _dotenv.py: loads jetstan-agent/.env for local development (a
# no-op in production, where systemd's EnvironmentFile= already
# populates the environment) - including when jetstan-cli's
# jetstan_deploy.py imports this module directly, independent of import
# order.
load_local_env()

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
_ENV_DOCKER_IMAGE = "DOCKER_IMAGE"
_ENV_GHCR_USERNAME = "GHCR_USERNAME"
_ENV_GHCR_TOKEN = "GHCR_TOKEN"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def read_machine_id() -> str:
    """Read systemd's stable, unique-per-install ``/etc/machine-id``.

    Returns ``""`` if unreadable (a non-systemd dev environment, mainly)
    rather than raising - every caller already has its own fallback for
    that case. Shared by ``_default_client_id`` below and, for the same
    reason (a stable-per-device value with no extra dependency), by
    ``fingerprint.py``'s hardware-fingerprint generation - factored out
    here instead of each reading the file itself.
    """
    try:
        return Path("/etc/machine-id").read_text().strip()
    except OSError:
        return ""


def _default_client_id() -> str:
    """A per-machine-unique default client ID.

    Deliberately not a fixed string: two devices sharing one MQTT
    client_id is a real, already-hit failure mode - the broker
    disconnects whichever connected first the instant the second one
    connects (same behavior ``jetstan_cli.jetstan_deploy``'s one-shot
    publish had to work around). ``/etc/machine-id`` is systemd's own
    stable, unique-per-install identifier, present on every real
    deployment target; ``uuid.getnode()`` (MAC-address-derived) is a
    reasonable fallback for non-systemd dev environments where it's
    absent.
    """
    machine_id = read_machine_id()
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
        host = os.environ.get(_ENV_HOST, "")
        username = os.environ.get(_ENV_USERNAME, "")
        password = os.environ.get(_ENV_PASSWORD, "")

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


@dataclass(frozen=True)
class DockerConfig:
    """Configuration for Docker/GHCR-based vehicle-software deployment
    (Phase 2B) - a second, independent deployment path alongside the
    existing pip-based one (see ``updater.py``). Read fresh whenever a
    ``software.docker_available`` message arrives (see
    ``docker_updater.py``), never at import time: a device that never
    receives one never needs this configured at all, and a missing/bad
    value must reject that one message, not crash agent startup.

    ``image`` is this device's own configured expected repository (e.g.
    ``ghcr.io/itsniharsharma/jetstan-edge``, no tag/digest) - the actual
    security boundary against an untrusted or malformed MQTT message:
    ``docker_updater.py`` refuses to pull anything whose ``image`` field
    doesn't exactly match this value, so a compromised or buggy
    publisher can never redirect a device at an arbitrary registry (see
    that module's own docstring). ``ghcr_username``/``ghcr_token`` are
    only ever used for ``docker login``, and only ever passed via
    subprocess stdin - never a CLI argument, never logged, never part
    of any exception message (see docker_updater.py's own tests).
    """

    image: str
    registry: str
    ghcr_username: str
    ghcr_token: str

    @classmethod
    def from_env(cls) -> "DockerConfig":
        image = os.environ.get(_ENV_DOCKER_IMAGE)
        username = os.environ.get(_ENV_GHCR_USERNAME)
        token = os.environ.get(_ENV_GHCR_TOKEN)

        missing = [
            name
            for name, value in (
                (_ENV_DOCKER_IMAGE, image),
                (_ENV_GHCR_USERNAME, username),
                (_ENV_GHCR_TOKEN, token),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}"
            )

        return cls(
            image=image,
            registry=image.split("/", 1)[0],
            ghcr_username=username,
            ghcr_token=token,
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
