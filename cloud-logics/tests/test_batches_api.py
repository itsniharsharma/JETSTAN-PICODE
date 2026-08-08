"""Tests for cloud_logics.api.batches - the public "batch" HTTP surface.

Service/repository functions are mocked at the names api/batches.py
imports them under, matching test_devices_api.py's and
test_deployment_groups_api.py's own convention.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cloud_logics.batch_assignments.service import AssignResult, BatchNotFoundError, DeviceNotFoundError
from cloud_logics.deployment_groups.repository import DeploymentGroup, DeploymentGroupAlreadyExistsError
from cloud_logics.provisioning.repository import Device

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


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


def _batch(**overrides) -> DeploymentGroup:
    defaults = dict(id=1, name="MFG-20260807-L01", next_serial_number=1, created_at=_NOW)
    return DeploymentGroup(**{**defaults, **overrides})


def _device(**overrides) -> Device:
    defaults = dict(
        device_uuid="11111111-1111-1111-1111-111111111111",
        deployment_group_id=1,
        deployment_group_name="MFG-20260807-L01",
        serial_number="MFG-20260807-L01-000001",
        identity_hash="hash",
        hardware_fingerprint={"machine_id": "abc"},
        agent_version="0.2.11",
        schema_version=1,
        created_at=_NOW,
    )
    return Device(**{**defaults, **overrides})


def test_create_batch_returns_201_with_batch_vocabulary_only(client, mocker) -> None:
    mocker.patch("cloud_logics.api.batches.create_group", return_value=_batch())

    response = client.post("/batches", json={"batch_id": "MFG-20260807-L01"})

    assert response.status_code == 201
    body = response.json()
    assert body == {"batch_id": "MFG-20260807-L01", "created_at": "2026-01-01T00:00:00Z"}
    assert "name" not in body
    assert "deployment_group" not in body


def test_create_batch_returns_409_on_duplicate(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.batches.create_group",
        side_effect=DeploymentGroupAlreadyExistsError("MFG-20260807-L01"),
    )

    response = client.post("/batches", json={"batch_id": "MFG-20260807-L01"})

    assert response.status_code == 409


def test_list_batches_returns_every_batch(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.batches.list_groups",
        return_value=[_batch(id=1, name="MFG-20260807-L01"), _batch(id=2, name="MFG-20260901-L02")],
    )

    response = client.get("/batches")

    assert response.status_code == 200
    body = response.json()
    assert [b["batch_id"] for b in body] == ["MFG-20260807-L01", "MFG-20260901-L02"]


def test_list_batches_returns_empty_list_when_none_exist(client, mocker) -> None:
    mocker.patch("cloud_logics.api.batches.list_groups", return_value=[])

    response = client.get("/batches")

    assert response.status_code == 200
    assert response.json() == []


def test_show_batch_returns_200_when_found(client, mocker) -> None:
    mocker.patch("cloud_logics.api.batches.get_group_by_name", return_value=_batch())

    response = client.get("/batches/MFG-20260807-L01")

    assert response.status_code == 200
    assert response.json()["batch_id"] == "MFG-20260807-L01"


def test_show_batch_returns_404_when_missing(client, mocker) -> None:
    mocker.patch("cloud_logics.api.batches.get_group_by_name", return_value=None)

    response = client.get("/batches/does-not-exist")

    assert response.status_code == 404


def test_assign_returns_200_with_transition_details(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.batches.assign_device",
        return_value=AssignResult(
            device=_device(), from_batch_name="MFG-20260807-L01", to_batch_name="MFG-20260901-L02", changed=True
        ),
    )

    response = client.post(
        "/batches/assign",
        json={"device_serial_number": "MFG-20260807-L01-000001", "to_batch_id": "MFG-20260901-L02"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["changed"] is True
    assert body["from_batch_id"] == "MFG-20260807-L01"
    assert body["to_batch_id"] == "MFG-20260901-L02"


def test_assign_returns_200_with_changed_false_for_a_no_op(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.batches.assign_device",
        return_value=AssignResult(
            device=_device(), from_batch_name="MFG-20260807-L01", to_batch_name="MFG-20260807-L01", changed=False
        ),
    )

    response = client.post(
        "/batches/assign",
        json={"device_serial_number": "MFG-20260807-L01-000001", "to_batch_id": "MFG-20260807-L01"},
    )

    assert response.status_code == 200
    assert response.json()["changed"] is False


def test_assign_returns_404_when_device_missing(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.batches.assign_device",
        side_effect=DeviceNotFoundError("Device 'x' does not exist."),
    )

    response = client.post(
        "/batches/assign", json={"device_serial_number": "x", "to_batch_id": "MFG-20260807-L01"}
    )

    assert response.status_code == 404


def test_assign_returns_404_when_target_batch_missing(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.batches.assign_device",
        side_effect=BatchNotFoundError("Batch 'x' does not exist."),
    )

    response = client.post(
        "/batches/assign",
        json={"device_serial_number": "MFG-20260807-L01-000001", "to_batch_id": "x"},
    )

    assert response.status_code == 404
