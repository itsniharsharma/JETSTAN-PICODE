"""Tests for cloud_logics.config.settings."""

from __future__ import annotations

import pytest

from cloud_logics.config.settings import AppConfig, ConfigError, GHCRConfig, PostgresConfig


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


def test_ghcr_config_raises_when_required_vars_missing(monkeypatch) -> None:
    for name in ("GHCR_IMAGE", "GHCR_USERNAME", "GHCR_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ConfigError):
        GHCRConfig.from_env()


def test_ghcr_config_requires_username_even_when_image_and_token_are_set(monkeypatch) -> None:
    """Regression test: an earlier version of GHCRConfig had no
    `username` field at all, which let GHCRReleaseValidator send the
    raw PAT directly as a Bearer token - GHCR rejects that for a
    private package (see ghcr_release_validator.py's own module
    docstring). `username` is required precisely so the real Bearer
    token exchange (Basic auth with username:token) is always possible."""
    monkeypatch.setenv("GHCR_IMAGE", "itsniharsharma/jetstan-edge")
    monkeypatch.setenv("GHCR_TOKEN", "ghp_fakeTestTokenNeverRealDoNotFlag")  # noqa: S105
    monkeypatch.delenv("GHCR_USERNAME", raising=False)

    with pytest.raises(ConfigError, match="GHCR_USERNAME"):
        GHCRConfig.from_env()


def test_ghcr_config_builds_from_env_with_default_registry(monkeypatch) -> None:
    monkeypatch.setenv("GHCR_IMAGE", "itsniharsharma/jetstan-edge")
    monkeypatch.setenv("GHCR_USERNAME", "itsniharsharma")
    monkeypatch.setenv("GHCR_TOKEN", "ghp_fakeTestTokenNeverRealDoNotFlag")  # noqa: S105
    monkeypatch.delenv("GHCR_REGISTRY", raising=False)

    config = GHCRConfig.from_env()

    assert config.registry == "ghcr.io"
    assert config.image == "itsniharsharma/jetstan-edge"
    assert config.username == "itsniharsharma"
    assert config.token == "ghp_fakeTestTokenNeverRealDoNotFlag"  # noqa: S105


def test_ghcr_config_reads_registry_override(monkeypatch) -> None:
    monkeypatch.setenv("GHCR_IMAGE", "itsniharsharma/jetstan-edge")
    monkeypatch.setenv("GHCR_USERNAME", "itsniharsharma")
    monkeypatch.setenv("GHCR_TOKEN", "ghp_fakeTestTokenNeverRealDoNotFlag")  # noqa: S105
    monkeypatch.setenv("GHCR_REGISTRY", "custom-registry.example.com")

    config = GHCRConfig.from_env()

    assert config.registry == "custom-registry.example.com"
