"""Tests for cloud_logics.config.settings."""

from __future__ import annotations

import pytest

from cloud_logics.config.settings import AppConfig, ConfigError, PostgresConfig


def test_postgres_config_raises_when_required_vars_missing(monkeypatch) -> None:
    for name in ("POSTGRES_HOST", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ConfigError):
        PostgresConfig.from_env()


def test_postgres_config_builds_from_env(monkeypatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "db.internal")
    monkeypatch.setenv("POSTGRES_USER", "engineer")
    monkeypatch.setenv("POSTGRES_PASSWORD", "secret")
    monkeypatch.setenv("POSTGRES_DB", "jetstan")
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.delenv("POSTGRES_SSLMODE", raising=False)

    config = PostgresConfig.from_env()

    assert config.host == "db.internal"
    assert config.port == 5432
    assert config.sslmode == "require"
    assert "password=secret" in config.conninfo


def test_app_config_uses_defaults_when_env_unset(monkeypatch) -> None:
    for name in ("CLOUD_LOGICS_HOST", "CLOUD_LOGICS_PORT", "CLOUD_LOGICS_LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)

    config = AppConfig.from_env()

    assert config.host == "0.0.0.0"
    assert config.port == 8000
    assert config.log_level == "INFO"


def test_app_config_reads_overrides_from_env(monkeypatch) -> None:
    monkeypatch.setenv("CLOUD_LOGICS_HOST", "127.0.0.1")
    monkeypatch.setenv("CLOUD_LOGICS_PORT", "9000")
    monkeypatch.setenv("CLOUD_LOGICS_LOG_LEVEL", "debug")

    config = AppConfig.from_env()

    assert config.host == "127.0.0.1"
    assert config.port == 9000
    assert config.log_level == "DEBUG"
