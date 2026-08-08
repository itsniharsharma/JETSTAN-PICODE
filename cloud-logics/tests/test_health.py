"""Tests for cloud_logics.api.health."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _required_env(monkeypatch):
    # PostgresConfig.from_env() runs during the app's lifespan startup
    # (see main.py) - these just need to be present, not point at a
    # real database, since open_pool() never blocks on connectivity
    # (wait=False) and these tests mock check_connection() directly
    # rather than hitting a real PostgreSQL instance.
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_USER", "test")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test")
    monkeypatch.setenv("POSTGRES_DB", "test")


@pytest.fixture()
def client():
    from cloud_logics.main import app

    with TestClient(app) as test_client:
        yield test_client


def test_health_returns_healthy(client) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_health_database_returns_healthy_when_connection_succeeds(client, mocker) -> None:
    mocker.patch("cloud_logics.api.health.check_connection", return_value=True)

    response = client.get("/health/database")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_health_database_returns_503_when_connection_fails(client, mocker) -> None:
    mocker.patch("cloud_logics.api.health.check_connection", return_value=False)

    response = client.get("/health/database")

    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy"}
