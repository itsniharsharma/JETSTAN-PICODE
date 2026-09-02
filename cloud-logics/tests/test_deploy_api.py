"""Tests for cloud_logics.api.deploy - the HTTP transport layer.

The whole ``DeploymentEngine`` is swapped out via FastAPI's
``dependency_overrides`` rather than mocking psycopg/paho-mqtt/urllib
individually - this is the concrete proof that ``_build_engine`` is the
only seam the HTTP layer needs to replace to test everything above it
in isolation.

v1 scope: one endpoint, ``POST /deploy``, returns success/failure -
nothing to list or show (see deployment_engine/domain.py's own
docstring on why there is no deployment id or history).
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from cloud_logics.deployment_engine.domain import DeploymentResult, MatchedDevice
from cloud_logics.deployment_engine.errors import (
    NoFiltersProvidedError,
    NoMatchingDevicesError,
    ReleaseNotFoundError,
)


@pytest.fixture(autouse=True)
def _required_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "localhost")
    monkeypatch.setenv("POSTGRES_USER", "test")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test")
    monkeypatch.setenv("POSTGRES_DB", "test")


class _FakeEngine:
    """A minimal stand-in swapped in via dependency_overrides."""

    def __init__(self, *, result=None, error=None):
        self._result = result
        self._error = error
        self.calls: list[dict] = []

    async def deploy(self, *, release_version, filters):
        self.calls.append({"release_version": release_version, "filters": filters})
        if self._error is not None:
            raise self._error
        return self._result


def _override(fake_engine):
    from cloud_logics.api import deploy as deploy_module
    from cloud_logics.main import app

    app.dependency_overrides[deploy_module._build_engine] = lambda: fake_engine
    return app


@pytest.fixture()
def client():
    fake_engine = _FakeEngine(
        result=DeploymentResult(release_version="2.5.0", matched_device_count=3, published=True)
    )
    app = _override(fake_engine)

    with TestClient(app) as test_client:
        yield test_client, fake_engine

    app.dependency_overrides.clear()


def test_deploy_returns_200_with_the_outcome(client) -> None:
    test_client, _ = client

    response = test_client.post("/deploy", json={"release": "2.5.0", "batch": "QA"})

    assert response.status_code == 200
    body = response.json()
    assert body == {"release": "2.5.0", "matched_device_count": 3, "published": True}


def test_deploy_response_has_no_id_or_history_fields(client) -> None:
    """Explicit proof the audit-trail fields are gone, not just unused."""
    test_client, _ = client

    body = test_client.post("/deploy", json={"release": "2.5.0", "batch": "QA"}).json()

    for removed_field in ("id", "created_by", "created_at", "status", "mqtt_publish_status"):
        assert removed_field not in body


def test_deploy_passes_all_filters_through(client) -> None:
    test_client, fake_engine = client

    test_client.post(
        "/deploy",
        json={
            "release": "2.5.0",
            "batch": "QA",
            "division": "PB",
            "subdivision": "PB-LDH",
            "model": "Activa-E",
            "mfg_after": "2026-08-01T00:00:00Z",
        },
    )

    filters = fake_engine.calls[0]["filters"]
    assert filters.batch == "QA"
    assert filters.division == "PB"
    assert filters.subdivision == "PB-LDH"
    assert filters.model == "Activa-E"


def test_deploy_reports_publish_failure_as_a_200_with_published_false(client) -> None:
    test_client, fake_engine = client
    fake_engine._result = DeploymentResult(
        release_version="2.5.0", matched_device_count=3, published=False
    )

    response = test_client.post("/deploy", json={"release": "2.5.0", "batch": "QA"})

    assert response.status_code == 200
    assert response.json()["published"] is False


def test_deploy_returns_404_when_release_not_found() -> None:
    fake_engine = _FakeEngine(error=ReleaseNotFoundError("Release '9.9.9' is not published."))
    app = _override(fake_engine)
    try:
        with TestClient(app) as test_client:
            response = test_client.post("/deploy", json={"release": "9.9.9", "batch": "QA"})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404


def test_deploy_returns_422_when_no_filters_given() -> None:
    fake_engine = _FakeEngine(error=NoFiltersProvidedError("At least one filter is required."))
    app = _override(fake_engine)
    try:
        with TestClient(app) as test_client:
            response = test_client.post("/deploy", json={"release": "2.5.0"})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422


def test_deploy_returns_404_when_no_devices_match() -> None:
    fake_engine = _FakeEngine(error=NoMatchingDevicesError("No devices match the given filters."))
    app = _override(fake_engine)
    try:
        with TestClient(app) as test_client:
            response = test_client.post("/deploy", json={"release": "2.5.0", "batch": "QA"})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404


def test_deploy_returns_503_when_mqtt_not_configured(monkeypatch) -> None:
    """_build_engine's real (non-overridden) implementation - proves the
    fail-fast-on-missing-MQTT-config path without touching any other
    endpoint's ability to start."""
    monkeypatch.delenv("MQTT_HOST", raising=False)
    monkeypatch.delenv("MQTT_USERNAME", raising=False)
    monkeypatch.delenv("MQTT_PASSWORD", raising=False)
    from cloud_logics.main import app

    with TestClient(app) as test_client:
        response = test_client.post("/deploy", json={"release": "2.5.0", "batch": "QA"})

    assert response.status_code == 503
    assert "unavailable" in response.json()["detail"]


class _FakeDeviceSelector:
    """Stands in for PostgresDeviceSelector - no real PostgreSQL needed to
    prove _build_engine's real (non-overridden) wiring end to end."""

    def __init__(self, pool) -> None:
        del pool

    async def find_matching(self, filters):
        del filters
        return [MatchedDevice(device_uuid="11111111-1111-1111-1111-111111111111", serial_number="S1")]


def test_deploy_end_to_end_validates_software_and_publishes_software_available(
    monkeypatch, mocker
) -> None:
    """_build_engine's real (non-overridden) wiring, not _FakeEngine -
    proves a real `jetstan deploy` request validates jetstan_ev_software
    (never jetstan-agent) on PyPI and publishes 'software.available'
    (never 'ota.available') for the matched batch, end to end. This is
    the exact regression the vehicle-software deployment path exists to
    fix - see cloud_logics/api/deploy.py's own module comment."""
    monkeypatch.setenv("MQTT_HOST", "broker.example.com")
    monkeypatch.setenv("MQTT_USERNAME", "u")
    monkeypatch.setenv("MQTT_PASSWORD", "p")
    mocker.patch("cloud_logics.api.deploy.PostgresDeviceSelector", _FakeDeviceSelector)

    urlopen_response = mocker.MagicMock()
    urlopen_response.status = 200
    urlopen_response.__enter__.return_value = urlopen_response
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.pypi_release_validator.urllib.request.urlopen",
        return_value=urlopen_response,
    )
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    from cloud_logics.main import app

    with TestClient(app) as test_client:
        response = test_client.post(
            "/deploy", json={"release": "0.0.1", "batch": "MFG-20260808-L01"}
        )

    assert response.status_code == 200
    assert response.json() == {"release": "0.0.1", "matched_device_count": 1, "published": True}

    requested_url = urlopen.call_args.args[0]
    assert "jetstan_ev_software" in requested_url
    assert "jetstan-agent" not in requested_url

    published_payload = json.loads(publish_single.call_args.kwargs["payload"])
    assert published_payload == {"type": "software.available", "version": "0.0.1"}
    assert published_payload["type"] != "ota.available"


def test_deploy_omits_artifact_type_defaults_to_pypi_and_behaves_as_before(client) -> None:
    """Requirement 11: the default artifact_type is 'pypi' - a request
    that never mentions the field at all (every caller before this
    feature existed) must behave identically to one that says
    artifact_type='pypi' explicitly."""
    test_client, fake_engine = client

    response = test_client.post("/deploy", json={"release": "2.5.0", "batch": "QA"})

    assert response.status_code == 200
    assert response.json() == {"release": "2.5.0", "matched_device_count": 3, "published": True}
    assert len(fake_engine.calls) == 1


def _set_ghcr_env(monkeypatch) -> None:
    monkeypatch.setenv("GHCR_IMAGE", "itsniharsharma/jetstan-edge")
    monkeypatch.setenv("GHCR_USERNAME", "itsniharsharma")
    monkeypatch.setenv("GHCR_TOKEN", "ghp_fakeTestTokenNeverRealDoNotFlag")  # noqa: S105


def test_deploy_end_to_end_resolves_docker_image_and_publishes_software_docker_available(
    monkeypatch, mocker
) -> None:
    """_build_engine's real (non-overridden) wiring, not _FakeEngine -
    proves a real `jetstan deploy --artifact docker` request resolves
    the image/digest against GHCR (never PyPI) and publishes
    'software.docker_available' (never 'software.available' or
    'ota.available') for the matched batch, end to end. Mirrors
    test_deploy_end_to_end_validates_software_and_publishes_software_available
    above, one artifact type over."""
    monkeypatch.setenv("MQTT_HOST", "broker.example.com")
    monkeypatch.setenv("MQTT_USERNAME", "u")
    monkeypatch.setenv("MQTT_PASSWORD", "p")
    _set_ghcr_env(monkeypatch)
    mocker.patch("cloud_logics.api.deploy.PostgresDeviceSelector", _FakeDeviceSelector)

    digest = "sha256:" + "cd" * 32
    ghcr_response = mocker.MagicMock()
    ghcr_response.headers = {"Docker-Content-Digest": digest}
    ghcr_response.__enter__.return_value = ghcr_response
    urlopen = mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=ghcr_response,
    )
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    from cloud_logics.main import app

    with TestClient(app) as test_client:
        response = test_client.post(
            "/deploy",
            json={
                "release": "0.1.12",
                "artifact_type": "docker",
                "batch": "MFG-20260808-L01",
            },
        )

    assert response.status_code == 200
    assert response.json() == {"release": "0.1.12", "matched_device_count": 1, "published": True}

    request = urlopen.call_args.args[0]
    assert request.get_method() == "HEAD"
    assert "itsniharsharma/jetstan-edge" in request.full_url

    published_payload = json.loads(publish_single.call_args.kwargs["payload"])
    assert published_payload == {
        "type": "software.docker_available",
        "version": "0.1.12",
        "image": "ghcr.io/itsniharsharma/jetstan-edge:0.1.12",
        "digest": digest,
    }


def test_docker_deployment_never_publishes_software_available(monkeypatch, mocker) -> None:
    """Requirement 10: a Docker artifact must never be able to trigger
    the existing PyPI-oriented 'software.available' message - proven
    end to end, not just "the type field differs," but that the exact
    value 'software.available' never appears in what got published."""
    monkeypatch.setenv("MQTT_HOST", "broker.example.com")
    monkeypatch.setenv("MQTT_USERNAME", "u")
    monkeypatch.setenv("MQTT_PASSWORD", "p")
    _set_ghcr_env(monkeypatch)
    mocker.patch("cloud_logics.api.deploy.PostgresDeviceSelector", _FakeDeviceSelector)

    ghcr_response = mocker.MagicMock()
    ghcr_response.headers = {"Docker-Content-Digest": "sha256:" + "ef" * 32}
    ghcr_response.__enter__.return_value = ghcr_response
    mocker.patch(
        "cloud_logics.deployment_engine.adapters.ghcr_release_validator.urllib.request.urlopen",
        return_value=ghcr_response,
    )
    publish_single = mocker.patch(
        "cloud_logics.deployment_engine.adapters.mqtt_deployment_publisher.mqtt_publish.single"
    )

    from cloud_logics.main import app

    with TestClient(app) as test_client:
        response = test_client.post(
            "/deploy", json={"release": "0.1.12", "artifact_type": "docker", "batch": "QA"}
        )

    assert response.status_code == 200
    published_payload = json.loads(publish_single.call_args.kwargs["payload"])
    assert published_payload["type"] == "software.docker_available"
    assert published_payload["type"] != "software.available"


def test_docker_deployment_returns_503_when_ghcr_not_configured(monkeypatch) -> None:
    """Same fail-fast-on-missing-config contract MQTT already has (see
    test_deploy_returns_503_when_mqtt_not_configured) - a Docker request
    with no GHCR_IMAGE/GHCR_TOKEN configured must not proceed."""
    monkeypatch.setenv("MQTT_HOST", "broker.example.com")
    monkeypatch.setenv("MQTT_USERNAME", "u")
    monkeypatch.setenv("MQTT_PASSWORD", "p")
    monkeypatch.delenv("GHCR_IMAGE", raising=False)
    monkeypatch.delenv("GHCR_USERNAME", raising=False)
    monkeypatch.delenv("GHCR_TOKEN", raising=False)
    from cloud_logics.main import app

    with TestClient(app) as test_client:
        response = test_client.post(
            "/deploy", json={"release": "0.1.12", "artifact_type": "docker", "batch": "QA"}
        )

    assert response.status_code == 503
    assert "unavailable" in response.json()["detail"]


def test_deploy_rejects_an_unknown_artifact_type_with_422(client) -> None:
    """Explicit and safe (per this feature's own design requirement): an
    artifact_type outside {"pypi", "docker"} is a validation error, not
    silently treated as either known value. Uses the `client` fixture
    (dependency_overrides in place) rather than the real _build_engine,
    same reasoning as every other pure-validation test in this file
    (e.g. test_deploy_returns_422_when_no_filters_given) - Pydantic body
    validation and dependency resolution aren't strictly ordered by
    FastAPI, so a test of body validation alone must not depend on
    real MQTT/Postgres config succeeding too."""
    test_client, fake_engine = client

    response = test_client.post(
        "/deploy", json={"release": "0.1.12", "artifact_type": "npm", "batch": "QA"}
    )

    assert response.status_code == 422
    assert fake_engine.calls == []


def test_no_list_or_show_endpoints_exist() -> None:
    """Explicit proof the deployment-list/show API surface is gone."""
    from cloud_logics.main import app

    with TestClient(app) as test_client:
        list_response = test_client.get("/deploy")
        show_response = test_client.get("/deploy/1")

    assert list_response.status_code == 405  # GET not allowed on the POST-only action route
    assert show_response.status_code == 404  # no such route at all
