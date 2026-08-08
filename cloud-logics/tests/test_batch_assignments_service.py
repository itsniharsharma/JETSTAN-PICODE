"""Tests for cloud_logics.batch_assignments.service.

Repository functions are mocked at the names service.py imports them
under - same convention as test_provisioning_service.py - so this tests
the orchestration rule (device and batch must exist, same-batch is a
no-op, otherwise reassign+record atomically) without a real database.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from cloud_logics.batch_assignments.service import (
    BatchNotFoundError,
    DeviceNotFoundError,
    assign_device,
)
from cloud_logics.deployment_groups.repository import DeploymentGroup
from cloud_logics.provisioning.repository import Device

_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _batch(**overrides) -> DeploymentGroup:
    defaults = dict(id=2, name="MFG-20260901-L02", next_serial_number=1, created_at=_NOW)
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
        current_batch_id=1,
        current_batch_name="MFG-20260807-L01",
    )
    return Device(**{**defaults, **overrides})


@pytest.fixture(autouse=True)
def _pool(mocker):
    return mocker.Mock()


async def test_raises_when_device_does_not_exist(mocker, _pool) -> None:
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_device_by_serial_number", return_value=None
    )
    get_batch = mocker.patch("cloud_logics.batch_assignments.service.get_group_by_name")

    with pytest.raises(DeviceNotFoundError):
        await assign_device(_pool, device_serial_number="does-not-exist", to_batch_id="MFG-20260901-L02")

    get_batch.assert_not_called()


async def test_raises_when_target_batch_does_not_exist(mocker, _pool) -> None:
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_device_by_serial_number",
        return_value=_device(),
    )
    mocker.patch("cloud_logics.batch_assignments.service.get_group_by_name", return_value=None)
    record = mocker.patch("cloud_logics.batch_assignments.service.record_assignment")

    with pytest.raises(BatchNotFoundError):
        await assign_device(
            _pool, device_serial_number="MFG-20260807-L01-000001", to_batch_id="does-not-exist"
        )

    record.assert_not_called()


async def test_reassigning_to_the_current_batch_is_a_no_op(mocker, _pool) -> None:
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_device_by_serial_number",
        return_value=_device(current_batch_id=1, current_batch_name="MFG-20260807-L01"),
    )
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_group_by_name",
        return_value=_batch(id=1, name="MFG-20260807-L01"),
    )
    record = mocker.patch("cloud_logics.batch_assignments.service.record_assignment")

    result = await assign_device(
        _pool, device_serial_number="MFG-20260807-L01-000001", to_batch_id="MFG-20260807-L01"
    )

    assert result.changed is False
    assert result.from_batch_name == "MFG-20260807-L01"
    assert result.to_batch_name == "MFG-20260807-L01"
    record.assert_not_called()


async def test_reassigns_and_records_history_when_batch_differs(mocker, _pool) -> None:
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_device_by_serial_number",
        side_effect=[
            _device(current_batch_id=1, current_batch_name="MFG-20260807-L01"),
            _device(current_batch_id=2, current_batch_name="MFG-20260901-L02"),
        ],
    )
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_group_by_name",
        return_value=_batch(id=2, name="MFG-20260901-L02"),
    )
    record = mocker.patch("cloud_logics.batch_assignments.service.record_assignment")

    result = await assign_device(
        _pool, device_serial_number="MFG-20260807-L01-000001", to_batch_id="MFG-20260901-L02"
    )

    assert result.changed is True
    assert result.from_batch_name == "MFG-20260807-L01"
    assert result.to_batch_name == "MFG-20260901-L02"
    record.assert_called_once_with(
        _pool,
        device_uuid="11111111-1111-1111-1111-111111111111",
        from_batch_id=1,
        to_batch_id=2,
    )


async def test_falls_back_to_manufacturing_batch_when_current_batch_is_unset(mocker, _pool) -> None:
    """Defensive path (see service.py's own comment): a device whose
    current_batch_id/name are somehow still None must not crash - it
    falls back to its immutable manufacturing batch."""
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_device_by_serial_number",
        side_effect=[
            _device(current_batch_id=None, current_batch_name=None),
            _device(current_batch_id=2, current_batch_name="MFG-20260901-L02"),
        ],
    )
    mocker.patch(
        "cloud_logics.batch_assignments.service.get_group_by_name",
        return_value=_batch(id=2, name="MFG-20260901-L02"),
    )
    record = mocker.patch("cloud_logics.batch_assignments.service.record_assignment")

    result = await assign_device(
        _pool, device_serial_number="MFG-20260807-L01-000001", to_batch_id="MFG-20260901-L02"
    )

    assert result.from_batch_name == "MFG-20260807-L01"  # deployment_group_name fallback
    record.assert_called_once_with(
        _pool, device_uuid="11111111-1111-1111-1111-111111111111", from_batch_id=1, to_batch_id=2
    )
