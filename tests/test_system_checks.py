"""Tests for jetstan_agent.system_checks."""

from jetstan_agent import system_checks


def test_is_root_true_when_euid_zero(mocker) -> None:
    mocker.patch("os.geteuid", return_value=0, create=True)
    assert system_checks.is_root() is True


def test_is_root_false_when_euid_nonzero(mocker) -> None:
    mocker.patch("os.geteuid", return_value=1000, create=True)
    assert system_checks.is_root() is False


def test_has_systemd_true_when_dir_and_binary_present(mocker) -> None:
    mocker.patch("jetstan_agent.system_checks.Path.is_dir", return_value=True)
    mocker.patch("jetstan_agent.system_checks.shutil.which", return_value="/usr/bin/systemctl")
    assert system_checks.has_systemd() is True


def test_has_systemd_false_when_binary_missing(mocker) -> None:
    mocker.patch("jetstan_agent.system_checks.Path.is_dir", return_value=True)
    mocker.patch("jetstan_agent.system_checks.shutil.which", return_value=None)
    assert system_checks.has_systemd() is False


def test_os_release_pretty_name_parses_field(mocker, tmp_path) -> None:
    os_release = tmp_path / "os-release"
    os_release.write_text('NAME="Raspbian"\nPRETTY_NAME="Raspberry Pi OS Lite"\n')
    mocker.patch("jetstan_agent.system_checks._OS_RELEASE_PATH", os_release)

    assert system_checks.os_release_pretty_name() == "Raspberry Pi OS Lite"


def test_os_release_pretty_name_unknown_when_missing(mocker, tmp_path) -> None:
    mocker.patch("jetstan_agent.system_checks._OS_RELEASE_PATH", tmp_path / "missing")
    assert system_checks.os_release_pretty_name() == "unknown"
