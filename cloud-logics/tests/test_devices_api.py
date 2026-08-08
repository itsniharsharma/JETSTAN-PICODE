"""Tests for cloud_logics.api.devices."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cloud_logics.provisioning.repository import Device
from cloud_logics.provisioning.service import DeploymentGroupNotFoundError, ProvisionResult

_FINGERPRINT = {"machine_id": "abc", "cpu_serial": "123", "mac_address": "aa:bb", "hostname": "pi"}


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


def _device() -> Device:
    return Device(
        device_uuid="11111111-1111-1111-1111-111111111111",
        deployment_group_id=1,
        deployment_group_name="pilot-a",
        serial_number="pilot-a-000001",
        identity_hash="hash",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
        schema_version=1,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def _request_body() -> dict:
    return {
        "deployment_group": "pilot-a",
        "hardware_fingerprint": _FINGERPRINT,
        "agent_version": "0.2.11",
    }


def test_provision_returns_201_for_a_newly_created_device(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.devices.provision_device",
        return_value=ProvisionResult(device=_device(), created=True),
    )

    response = client.post("/devices/provision", json=_request_body())

    assert response.status_code == 201
    body = response.json()
    assert body["serial_number"] == "pilot-a-000001"
    assert body["deployment_group"] == "pilot-a"


def test_provision_returns_200_for_an_existing_device(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.devices.provision_device",
        return_value=ProvisionResult(device=_device(), created=False),
    )

    response = client.post("/devices/provision", json=_request_body())

    assert response.status_code == 200


def test_provision_request_accepts_manufacturing_metadata(client, mocker) -> None:
    """Phase 2: the fields jetstan-agent's `provision` command sends
    (division/subdivision/model/factory_id) round-trip into the response."""
    device = replace(
        _device(), division="PB", subdivision="PB-LDH", model="Activa-E", factory_id="PB-LDH-L01-000001"
    )
    provision_mock = mocker.patch(
        "cloud_logics.api.devices.provision_device",
        return_value=ProvisionResult(device=device, created=True),
    )

    body = _request_body()
    body.update(
        division="PB", subdivision="PB-LDH", model="Activa-E", factory_id="PB-LDH-L01-000001"
    )
    response = client.post("/devices/provision", json=body)

    assert response.status_code == 201
    response_body = response.json()
    assert response_body["division"] == "PB"
    assert response_body["subdivision"] == "PB-LDH"
    assert response_body["model"] == "Activa-E"
    assert response_body["factory_id"] == "PB-LDH-L01-000001"
    assert provision_mock.call_args.kwargs["division"] == "PB"
    assert provision_mock.call_args.kwargs["factory_id"] == "PB-LDH-L01-000001"


def test_provision_request_without_manufacturing_metadata_still_works(client, mocker) -> None:
    """Backward compatibility: the existing request shape (no manufacturing
    fields) must keep validating and returning cleanly - division/model/etc.
    simply come back null."""
    mocker.patch(
        "cloud_logics.api.devices.provision_device",
        return_value=ProvisionResult(device=_device(), created=True),
    )

    response = client.post("/devices/provision", json=_request_body())

    assert response.status_code == 201
    body = response.json()
    assert body["division"] is None
    assert body["factory_id"] is None


def test_provision_returns_404_when_deployment_group_missing(client, mocker) -> None:
    mocker.patch(
        "cloud_logics.api.devices.provision_device",
        side_effect=DeploymentGroupNotFoundError("does-not-exist"),
    )

    response = client.post("/devices/provision", json=_request_body())

    assert response.status_code == 404
