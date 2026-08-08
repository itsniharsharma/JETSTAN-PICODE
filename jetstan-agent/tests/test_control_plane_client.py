"""Tests for jetstan_agent.control_plane_client.

``urllib.request.urlopen`` is mocked at the module boundary - no real
network call happens in this suite, matching every other OS/network-facing
test in this package (see e.g. test_installer.py's own docstring).
"""

from __future__ import annotations

import json
import urllib.error

import pytest

from jetstan_agent import control_plane_client as cpc


def _set_api_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JETSTAN_API", "https://control-plane.example.com/")


def test_get_api_base_url_strips_trailing_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_api_url(monkeypatch)

    assert cpc.get_api_base_url() == "https://control-plane.example.com"


def test_get_api_base_url_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JETSTAN_API", raising=False)

    with pytest.raises(cpc.ConfigError):
        cpc.get_api_base_url()


def _fake_response(mocker, body: dict):
    response = mocker.MagicMock()
    response.read.return_value = json.dumps(body).encode("utf-8")
    response.__enter__.return_value = response
    return response


def test_provision_device_returns_identity_on_success(monkeypatch, mocker) -> None:
    _set_api_url(monkeypatch)
    response = _fake_response(
        mocker,
        {
            "device_uuid": "11111111-1111-1111-1111-111111111111",
            "serial_number": "MFG-20260807-L01-000001",
            "identity_hash": "abc123",
        },
    )
    mocker.patch("jetstan_agent.control_plane_client.urllib.request.urlopen", return_value=response)

    identity = cpc.provision_device(
        batch="MFG-20260807-L01",
        division="PB",
        subdivision="PB-LDH",
        model="Activa-E",
        factory_id="PB-LDH-L01-000001",
        hardware_fingerprint={"machine_id": "abc"},
        agent_version="0.2.11",
    )

    assert identity.device_uuid == "11111111-1111-1111-1111-111111111111"
    assert identity.serial_number == "MFG-20260807-L01-000001"
    assert identity.identity_hash == "abc123"


def test_provision_device_sends_batch_as_deployment_group(monkeypatch, mocker) -> None:
    """cloud-logics's field is still named `deployment_group` (see this
    module's own docstring on why Phase 2 didn't rename it) - the CLI's
    `--batch` value must land there, not under a `batch` key."""
    _set_api_url(monkeypatch)
    response = _fake_response(
        mocker,
        {"device_uuid": "u", "serial_number": "s", "identity_hash": "h"},
    )
    urlopen = mocker.patch(
        "jetstan_agent.control_plane_client.urllib.request.urlopen", return_value=response
    )

    cpc.provision_device(
        batch="MFG-20260807-L01",
        division="PB",
        subdivision="PB-LDH",
        model="Activa-E",
        factory_id="PB-LDH-L01-000001",
        hardware_fingerprint={"machine_id": "abc"},
        agent_version="0.2.11",
    )

    sent_request = urlopen.call_args.args[0]
    sent_body = json.loads(sent_request.data)
    assert sent_body["deployment_group"] == "MFG-20260807-L01"
    assert "batch" not in sent_body


def test_provision_device_raises_control_plane_error_on_http_error(monkeypatch, mocker) -> None:
    _set_api_url(monkeypatch)
    error = urllib.error.HTTPError(
        url="http://x", code=404, msg="not found", hdrs=None, fp=mocker.Mock()
    )
    error.fp.read.return_value = b'{"detail": "batch does not exist"}'
    mocker.patch("jetstan_agent.control_plane_client.urllib.request.urlopen", side_effect=error)

    with pytest.raises(cpc.ControlPlaneError, match="batch does not exist"):
        cpc.provision_device(
            batch="does-not-exist",
            division="PB",
            subdivision="PB-LDH",
            model="Activa-E",
            factory_id="PB-LDH-L01-000001",
            hardware_fingerprint={"machine_id": "abc"},
            agent_version="0.2.11",
        )


def test_provision_device_raises_control_plane_error_when_unreachable(monkeypatch, mocker) -> None:
    _set_api_url(monkeypatch)
    mocker.patch(
        "jetstan_agent.control_plane_client.urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    )

    with pytest.raises(cpc.ControlPlaneError, match="Cannot reach cloud-logics"):
        cpc.provision_device(
            batch="MFG-20260807-L01",
            division="PB",
            subdivision="PB-LDH",
            model="Activa-E",
            factory_id="PB-LDH-L01-000001",
            hardware_fingerprint={"machine_id": "abc"},
            agent_version="0.2.11",
        )


def test_provision_device_raises_control_plane_error_on_malformed_response(monkeypatch, mocker) -> None:
    _set_api_url(monkeypatch)
    response = _fake_response(mocker, {"unexpected": "shape"})
    mocker.patch("jetstan_agent.control_plane_client.urllib.request.urlopen", return_value=response)

    with pytest.raises(cpc.ControlPlaneError, match="unexpected response"):
        cpc.provision_device(
            batch="MFG-20260807-L01",
            division="PB",
            subdivision="PB-LDH",
            model="Activa-E",
            factory_id="PB-LDH-L01-000001",
            hardware_fingerprint={"machine_id": "abc"},
            agent_version="0.2.11",
        )
