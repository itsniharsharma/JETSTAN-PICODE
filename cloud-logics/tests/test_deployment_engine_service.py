"""Tests for cloud_logics.deployment_engine.service.

Every collaborator here is a hand-written fake implementing the same
Protocol the real adapter does (see ports.py) - not a mock of psycopg or
paho-mqtt. This is the concrete proof that the engine has zero
infrastructure dependency: this whole file imports nothing beyond
stdlib and deployment_engine itself.

v1 scope: validate release -> resolve devices -> publish MQTT -> report
success/failure. Nothing is persisted, so there is nothing here about
history, ids, or created_by (see domain.py's own docstring).
"""

from __future__ import annotations

import pytest

from cloud_logics.deployment_engine.domain import DeploymentFilters, MatchedDevice
from cloud_logics.deployment_engine.errors import (
    NoFiltersProvidedError,
    NoMatchingDevicesError,
    ReleaseNotFoundError,
)
from cloud_logics.deployment_engine.service import DeploymentEngine


class FakeReleaseValidator:
    def __init__(self, existing_versions: set[str]) -> None:
        self._existing = existing_versions

    async def release_exists(self, version: str) -> bool:
        return version in self._existing


class FakeDeviceSelector:
    def __init__(self, devices: list[MatchedDevice]) -> None:
        self._devices = devices
        self.last_filters: DeploymentFilters | None = None

    async def find_matching(self, filters: DeploymentFilters) -> list[MatchedDevice]:
        self.last_filters = filters
        return self._devices


class FakePublisher:
    def __init__(self, should_succeed: bool = True) -> None:
        self.should_succeed = should_succeed
        self.calls: list[str] = []

    async def publish(self, *, release_version: str) -> bool:
        self.calls.append(release_version)
        return self.should_succeed


def _engine(**overrides):
    fakes = dict(
        release_validator=FakeReleaseValidator({"2.5.0"}),
        device_selector=FakeDeviceSelector([MatchedDevice(device_uuid="u1", serial_number="s1")]),
        publisher=FakePublisher(),
    )
    fakes.update(overrides)
    return DeploymentEngine(**fakes), fakes


async def test_returns_a_published_result_on_the_happy_path() -> None:
    engine, fakes = _engine()

    result = await engine.deploy(release_version="2.5.0", filters=DeploymentFilters(batch="QA"))

    assert result.release_version == "2.5.0"
    assert result.matched_device_count == 1
    assert result.published is True
    assert fakes["publisher"].calls == ["2.5.0"]


async def test_composes_multiple_filters_with_and() -> None:
    engine, fakes = _engine()
    filters = DeploymentFilters(batch="QA", division="PB", model="Activa-E")

    await engine.deploy(release_version="2.5.0", filters=filters)

    assert fakes["device_selector"].last_filters == filters


async def test_rejects_a_release_that_is_not_published() -> None:
    engine, fakes = _engine(release_validator=FakeReleaseValidator(set()))

    with pytest.raises(ReleaseNotFoundError):
        await engine.deploy(release_version="9.9.9", filters=DeploymentFilters(batch="QA"))

    assert fakes["publisher"].calls == []


async def test_rejects_a_deployment_with_no_filters_at_all() -> None:
    engine, fakes = _engine()

    with pytest.raises(NoFiltersProvidedError):
        await engine.deploy(release_version="2.5.0", filters=DeploymentFilters())

    assert fakes["publisher"].calls == []


async def test_rejects_a_deployment_that_matches_zero_devices() -> None:
    engine, fakes = _engine(device_selector=FakeDeviceSelector([]))

    with pytest.raises(NoMatchingDevicesError):
        await engine.deploy(release_version="2.5.0", filters=DeploymentFilters(batch="QA"))

    assert fakes["publisher"].calls == []


async def test_a_failed_mqtt_publish_is_reported_not_raised() -> None:
    engine, _ = _engine(publisher=FakePublisher(should_succeed=False))

    result = await engine.deploy(release_version="2.5.0", filters=DeploymentFilters(batch="QA"))

    assert result.published is False
    assert result.matched_device_count == 1
