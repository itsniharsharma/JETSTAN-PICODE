"""Tests for jetstan_agent.provision.

Every collaborator (cloud-logics registration, installer.main, hardware
fingerprinting) is mocked at the function boundary - this suite proves
the orchestration (register first, stop before touching the system if
that fails, delegate installation, record metadata last), not any one
collaborator's own behavior (each already has its own test module).
"""

from __future__ import annotations

import json

import pytest

from jetstan_agent import provision
from jetstan_agent.control_plane_client import ControlPlaneError, DeviceIdentity

_IDENTITY = DeviceIdentity(
    device_uuid="11111111-1111-1111-1111-111111111111",
    serial_number="MFG-20260807-L01-000001",
    identity_hash="abc123",
)

_ARGV = [
    "--batch", "MFG-20260807-L01",
    "--division", "PB",
    "--subdivision", "PB-LDH",
    "--model", "Activa-E",
    "--factory-id", "PB-LDH-L01-000001",
]


@pytest.fixture
def rig(tmp_path, mocker):
    mocker.patch.object(provision.installer, "ETC_DIR", tmp_path / "etc" / "jetstan")
    mocker.patch("jetstan_agent.provision.generate_hardware_fingerprint", return_value={"machine_id": "abc"})
    mocker.patch("jetstan_agent.provision.current_version", return_value="0.2.11")
    register = mocker.patch("jetstan_agent.provision.provision_device", return_value=_IDENTITY)
    install = mocker.patch.object(provision.installer, "main", return_value=0)
    return register, install


def test_registers_then_installs_then_stores_metadata(rig) -> None:
    register, install = rig

    result = provision.main(_ARGV)

    assert result == 0
    register.assert_called_once_with(
        batch="MFG-20260807-L01",
        division="PB",
        subdivision="PB-LDH",
        model="Activa-E",
        factory_id="PB-LDH-L01-000001",
        hardware_fingerprint={"machine_id": "abc"},
        agent_version="0.2.11",
    )
    install.assert_called_once_with([])

    metadata_path = provision.installer.ETC_DIR / provision.DEVICE_METADATA_FILENAME
    stored = json.loads(metadata_path.read_text())
    assert stored["device_uuid"] == "11111111-1111-1111-1111-111111111111"
    assert stored["batch"] == "MFG-20260807-L01"
    assert stored["factory_id"] == "PB-LDH-L01-000001"


def test_unrecognized_arguments_are_forwarded_to_installer(rig) -> None:
    _, install = rig

    provision.main(_ARGV + ["--mqtt-host", "broker.example.com", "--mqtt-username", "u"])

    forwarded = install.call_args.args[0]
    assert forwarded == ["--mqtt-host", "broker.example.com", "--mqtt-username", "u"]


def test_stops_before_installing_when_registration_fails(rig) -> None:
    register, install = rig
    register.side_effect = ControlPlaneError("cloud-logics unreachable")

    result = provision.main(_ARGV)

    assert result == 1
    install.assert_not_called()


def test_returns_installer_failure_code_without_writing_metadata(rig) -> None:
    _, install = rig
    install.return_value = 1

    result = provision.main(_ARGV)

    assert result == 1
    metadata_path = provision.installer.ETC_DIR / provision.DEVICE_METADATA_FILENAME
    assert not metadata_path.exists()


def test_missing_required_flag_exits_before_registering(rig) -> None:
    register, install = rig
    incomplete_argv = ["--batch", "MFG-20260807-L01"]  # missing --division etc.

    with pytest.raises(SystemExit):
        provision.main(incomplete_argv)

    register.assert_not_called()
    install.assert_not_called()


def test_metadata_write_failure_does_not_undo_a_successful_install(rig, mocker) -> None:
    """Best-effort, non-fatal - mirrors updater.py's own marker-write contract."""
    _, install = rig
    mocker.patch(
        "jetstan_agent.provision.atomic_write", side_effect=OSError("disk full")
    )

    result = provision.main(_ARGV)

    assert result == 0
    install.assert_called_once()
