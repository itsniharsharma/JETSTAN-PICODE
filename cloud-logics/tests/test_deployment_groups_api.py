"""Tests for cloud_logics.api.deployment_groups."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cloud_logics.deployment_groups.repository import DeploymentGroup, DeploymentGroupAlreadyExistsError


@pytest.fixture(autouse=True)
def _required_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_USER", "test")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test")
    monkeypatch.setenv("POSTGRES_DB", "test")


@pytest.fixture()
def client():
    from cloud_logics.main import app

    with TestClient(app) as test_client:
        yield test_client


def test_create_deployment_group_returns_201(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.deployment_groups.create_group",
        return_value=DeploymentGroup(
            id=1, name="pilot-a", next_serial_number=1, created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)
        ),
    )

    response = client.post("/deployment-groups", json={"name": "pilot-a"})

    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 1
    assert body["name"] == "pilot-a"


def test_create_deployment_group_returns_409_on_duplicate_name(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.deployment_groups.create_group",
        side_effect=DeploymentGroupAlreadyExistsError("pilot-a"),
    )

    response = client.post("/deployment-groups", json={"name": "pilot-a"})

    assert response.status_code == 409
