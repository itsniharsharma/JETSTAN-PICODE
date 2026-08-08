"""Runtime configuration for the Control Plane.

Mirrors ``jetstan_agent/config.py``'s own established pattern (frozen
dataclass + ``from_env()`` classmethod, non-secret values default,
secrets don't) rather than inventing a new one - this repo already has
a convention for this.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Loads variables from cloud-logics/.env (if present) into the process
# environment for local development. Anchored to __file__, not a bare
# load_dotenv() relying on upward search from cwd, for the same reason
# jetstan_agent/config.py anchors its own: this module is two levels
# under the cloud-logics/ project root regardless of where the calling
# process's cwd happens to be. Never overrides variables already set,
# so real deployments (a future Lambda, CI) are unaffected. A no-op
# when no .env file exists, so this is always safe to call.
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

DEFAULT_APP_HOST = "0.0.0.0"
DEFAULT_APP_PORT = 8000
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_POSTGRES_PORT = 5432
DEFAULT_POSTGRES_SSLMODE = "require"
DEFAULT_MQTT_PORT = 8883  # HiveMQ Cloud TLS port
DEFAULT_MQTT_TOPIC = "jetstan/demo/update"

_ENV_APP_HOST = "CLOUD_LOGICS_HOST"
_ENV_APP_PORT = "CLOUD_LOGICS_PORT"
_ENV_LOG_LEVEL = "CLOUD_LOGICS_LOG_LEVEL"
_ENV_PG_HOST = "POSTGRES_HOST"
_ENV_PG_PORT = "POSTGRES_PORT"
_ENV_PG_USER = "POSTGRES_USER"
_ENV_PG_PASSWORD = "POSTGRES_PASSWORD"
_ENV_PG_DB = "POSTGRES_DB"
_ENV_PG_SSLMODE = "POSTGRES_SSLMODE"
_ENV_MQTT_HOST = "MQTT_HOST"
_ENV_MQTT_PORT = "MQTT_PORT"
_ENV_MQTT_USERNAME = "MQTT_USERNAME"
_ENV_MQTT_PASSWORD = "MQTT_PASSWORD"
_ENV_MQTT_TOPIC = "MQTT_TOPIC"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class AppConfig:
    """Settings for the HTTP server itself - all optional, sane local
    defaults, since none of these are secrets."""

    host: str
    port: int
    log_level: str

    @classmethod
    def from_env(cls) -> "AppConfig":
        return cls(
            host=os.environ.get(_ENV_APP_HOST, DEFAULT_APP_HOST),
            port=int(os.environ.get(_ENV_APP_PORT, DEFAULT_APP_PORT)),
            log_level=os.environ.get(_ENV_LOG_LEVEL, DEFAULT_LOG_LEVEL).upper(),
        )


@dataclass(frozen=True)
class PostgresConfig:
    """Connection settings for PostgreSQL. Credentials have no default
    and must be supplied via environment variables - they must never be
    committed to source control."""

    host: str
    port: int
    user: str
    password: str
    dbname: str
    sslmode: str

    @property
    def conninfo(self) -> str:
        """A libpq connection string, built from the fields above."""
        return (
            f"host={self.host} port={self.port} user={self.user} "
            f"password={self.password} dbname={self.dbname} sslmode={self.sslmode}"
        )

    @classmethod
    def from_env(cls) -> "PostgresConfig":
        host = os.environ.get(_ENV_PG_HOST)
        user = os.environ.get(_ENV_PG_USER)
        password = os.environ.get(_ENV_PG_PASSWORD)
        dbname = os.environ.get(_ENV_PG_DB)

        missing = [
            name
            for name, value in (
                (_ENV_PG_HOST, host),
                (_ENV_PG_USER, user),
                (_ENV_PG_PASSWORD, password),
                (_ENV_PG_DB, dbname),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}"
            )

        return cls(
            host=host,
            port=int(os.environ.get(_ENV_PG_PORT, DEFAULT_POSTGRES_PORT)),
            user=user,
            password=password,
            dbname=dbname,
            sslmode=os.environ.get(_ENV_PG_SSLMODE, DEFAULT_POSTGRES_SSLMODE),
        )


@dataclass(frozen=True)
class MQTTConfig:
    """Connection settings for the same HiveMQ Cloud broker
    ``jetstan-agent`` connects to (Phase 2, Module 3: the deployment
    engine needs to publish to it - see
    ``deployment_engine/adapters/mqtt_deployment_publisher.py``).

    Deliberately a separate definition from ``jetstan_agent/config.py``'s
    own ``MQTTConfig``, not a shared import: cloud-logics and
    jetstan-agent are independently deployable projects that must never
    import each other. The two configs share the same environment
    variable names (``MQTT_HOST``, etc.) by *convention* - both read the
    same broker credentials from their own process environment - not by
    any code-level coupling; each project's ``MQTTConfig`` can change
    independently without breaking the other, as long as the operator
    keeps pointing both at the same broker.
    """

    host: str
    port: int
    username: str
    password: str
    topic: str

    @classmethod
    def from_env(cls) -> "MQTTConfig":
        host = os.environ.get(_ENV_MQTT_HOST)
        username = os.environ.get(_ENV_MQTT_USERNAME)
        password = os.environ.get(_ENV_MQTT_PASSWORD)

        missing = [
            name
            for name, value in (
                (_ENV_MQTT_HOST, host),
                (_ENV_MQTT_USERNAME, username),
                (_ENV_MQTT_PASSWORD, password),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}"
            )

        return cls(
            host=host,
            port=int(os.environ.get(_ENV_MQTT_PORT, DEFAULT_MQTT_PORT)),
            username=username,
            password=password,
            topic=os.environ.get(_ENV_MQTT_TOPIC, DEFAULT_MQTT_TOPIC),
        )
