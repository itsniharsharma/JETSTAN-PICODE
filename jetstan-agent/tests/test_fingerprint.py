"""Tests for jetstan_agent.fingerprint."""

from __future__ import annotations

from jetstan_agent import fingerprint


def test_generate_hardware_fingerprint_combines_all_three_signals(mocker) -> None:
    mocker.patch("jetstan_agent.fingerprint.read_machine_id", return_value="abcdef0123456789")
    mocker.patch("jetstan_agent.fingerprint._read_cpu_serial", return_value="1000000012345678")
    mocker.patch("jetstan_agent.fingerprint.uuid.getnode", return_value=0x001122334455)

    result = fingerprint.generate_hardware_fingerprint()

    assert result == {
        "machine_id": "abcdef0123456789",
        "cpu_serial": "1000000012345678",
        "mac_address": "001122334455",
    }


def test_generate_hardware_fingerprint_degrades_gracefully_when_signals_are_unavailable(
    mocker,
) -> None:
    """A dev machine / CI with no /etc/machine-id or /proc/cpuinfo still
    produces a valid (if less unique) fingerprint dict - never raises."""
    mocker.patch("jetstan_agent.fingerprint.read_machine_id", return_value="")
    mocker.patch("jetstan_agent.fingerprint._read_cpu_serial", return_value="")
    mocker.patch("jetstan_agent.fingerprint.uuid.getnode", return_value=0x001122334455)

    result = fingerprint.generate_hardware_fingerprint()

    assert result["machine_id"] == ""
    assert result["cpu_serial"] == ""
    assert result["mac_address"] == "001122334455"


def test_read_cpu_serial_parses_the_serial_line(mocker) -> None:
    fake_cpuinfo = "processor\t: 0\nHardware\t: BCM2835\nSerial\t\t: 000000001a2b3c4d\n"
    fake_path = mocker.Mock()
    fake_path.read_text.return_value = fake_cpuinfo
    mocker.patch("jetstan_agent.fingerprint._CPUINFO_PATH", fake_path)

    assert fingerprint._read_cpu_serial() == "000000001a2b3c4d"


def test_read_cpu_serial_returns_empty_string_when_no_serial_line_present(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.read_text.return_value = "processor\t: 0\nHardware\t: x86_64\n"
    mocker.patch("jetstan_agent.fingerprint._CPUINFO_PATH", fake_path)

    assert fingerprint._read_cpu_serial() == ""


def test_read_cpu_serial_returns_empty_string_when_cpuinfo_is_unreadable(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.read_text.side_effect = OSError("no such file")
    mocker.patch("jetstan_agent.fingerprint._CPUINFO_PATH", fake_path)

    assert fingerprint._read_cpu_serial() == ""
