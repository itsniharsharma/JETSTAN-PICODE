"""Tests for cloud_logics.provisioning.service.

Repository functions are mocked at the names service.py imports them
under - this tests the orchestration rules (group must exist, dedup by
fingerprint, allocate-then-persist, race recovery) without a real
database. See tests/test_fingerprint.py and tests/test_serial.py for
the pure logic these rules build on.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from cloud_logics.deployment_groups.repository import DeploymentGroup
from cloud_logics.provisioning.repository import Device, DeviceAlreadyExistsError
from cloud_logics.provisioning.service import DeploymentGroupNotFoundError, provision_device

_FINGERPRINT = {"machine_id": "abc", "cpu_serial": "123", "mac_address": "aa:bb", "hostname": "pi"}
_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _group(**overrides) -> DeploymentGroup:
    defaults = dict(id=1, name="pilot-a", next_serial_number=1, created_at=_NOW)
    return DeploymentGroup(**{**defaults, **overrides})


def _device(**overrides) -> Device:
    defaults = dict(
        device_uuid="11111111-1111-1111-1111-111111111111",
        deployment_group_id=1,
        deployment_group_name="pilot-a",
        serial_number="pilot-a-000001",
        identity_hash="hash",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
        schema_version=1,
        created_at=_NOW,
    )
    return Device(**{**defaults, **overrides})


@pytest.fixture(autouse=True)
def _pool(mocker):
    return mocker.Mock()


async def test_raises_when_deployment_group_does_not_exist(mocker, _pool) -> None:
    mocker.patch("cloud_logics.provisioning.service.get_group_by_name", return_value=None)
    get_by_hash = mocker.patch("cloud_logics.provisioning.service.get_device_by_identity_hash")

    with pytest.raises(DeploymentGroupNotFoundError):
        await provision_device(
            _pool,
            deployment_group="does-not-exist",
            hardware_fingerprint=_FINGERPRINT,
            agent_version="0.2.11",
        )

    get_by_hash.assert_not_called()


async def test_returns_existing_identity_without_creating_a_new_device(mocker, _pool) -> None:
    mocker.patch("cloud_logics.provisioning.service.get_group_by_name", return_value=_group())
    existing = _device()
    mocker.patch(
        "cloud_logics.provisioning.service.get_device_by_identity_hash", return_value=existing
    )
    allocate = mocker.patch("cloud_logics.provisioning.service.allocate_serial_number")
    create = mocker.patch("cloud_logics.provisioning.service.create_device")

    result = await provision_device(
        _pool,
        deployment_group="pilot-a",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
    )

    assert result.created is False
    assert result.device is existing
    allocate.assert_not_called()
    create.assert_not_called()


async def test_creates_a_new_device_when_not_already_provisioned(mocker, _pool) -> None:
    mocker.patch("cloud_logics.provisioning.service.get_group_by_name", return_value=_group())
    mocker.patch(
        "cloud_logics.provisioning.service.get_device_by_identity_hash", return_value=None
    )
    mocker.patch("cloud_logics.provisioning.service.allocate_serial_number", return_value=1)
    created_device = _device()
    create = mocker.patch(
        "cloud_logics.provisioning.service.create_device", return_value=created_device
    )

    result = await provision_device(
        _pool,
        deployment_group="pilot-a",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
    )

    assert result.created is True
    assert result.device is created_device
    create.assert_called_once()
    assert create.call_args.kwargs["serial_number"] == "pilot-a-000001"
    assert create.call_args.kwargs["deployment_group_id"] == 1


async def test_passes_manufacturing_metadata_through_to_create_device(mocker, _pool) -> None:
    """Phase 2: batch/division/subdivision/model/factory_id are plain
    pass-through data, not business rules - this only proves the wiring,
    the dedup/allocation rules above are unaffected and untested again."""
    mocker.patch("cloud_logics.provisioning.service.get_group_by_name", return_value=_group())
    mocker.patch(
        "cloud_logics.provisioning.service.get_device_by_identity_hash", return_value=None
    )
    mocker.patch("cloud_logics.provisioning.service.allocate_serial_number", return_value=1)
    create = mocker.patch(
        "cloud_logics.provisioning.service.create_device", return_value=_device()
    )

    await provision_device(
        _pool,
        deployment_group="pilot-a",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
        division="PB",
        subdivision="PB-LDH",
        model="Activa-E",
        factory_id="PB-LDH-L01-000001",
    )

    assert create.call_args.kwargs["division"] == "PB"
    assert create.call_args.kwargs["subdivision"] == "PB-LDH"
    assert create.call_args.kwargs["model"] == "Activa-E"
    assert create.call_args.kwargs["factory_id"] == "PB-LDH-L01-000001"


async def test_manufacturing_metadata_defaults_to_none_when_not_supplied(mocker, _pool) -> None:
    """Backward compatibility: a caller that only ever sent
    deployment_group/hardware_fingerprint/agent_version (every existing
    test above) must keep working unchanged."""
    mocker.patch("cloud_logics.provisioning.service.get_group_by_name", return_value=_group())
    mocker.patch(
        "cloud_logics.provisioning.service.get_device_by_identity_hash", return_value=None
    )
    mocker.patch("cloud_logics.provisioning.service.allocate_serial_number", return_value=1)
    create = mocker.patch(
        "cloud_logics.provisioning.service.create_device", return_value=_device()
    )

    await provision_device(
        _pool,
        deployment_group="pilot-a",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
    )

    assert create.call_args.kwargs["division"] is None
    assert create.call_args.kwargs["subdivision"] is None
    assert create.call_args.kwargs["model"] is None
    assert create.call_args.kwargs["factory_id"] is None


async def test_recovers_by_returning_the_winner_of_a_concurrent_provisioning_race(
    mocker, _pool
) -> None:
    mocker.patch("cloud_logics.provisioning.service.get_group_by_name", return_value=_group())
    winner = _device()
    mocker.patch(
        "cloud_logics.provisioning.service.get_device_by_identity_hash",
        side_effect=[None, winner],
    )
    mocker.patch("cloud_logics.provisioning.service.allocate_serial_number", return_value=1)
    mocker.patch(
        "cloud_logics.provisioning.service.create_device",
        side_effect=DeviceAlreadyExistsError("hash"),
    )

    result = await provision_device(
        _pool,
        deployment_group="pilot-a",
        hardware_fingerprint=_FINGERPRINT,
        agent_version="0.2.11",
    )

    assert result.created is False
    assert result.device is winner
