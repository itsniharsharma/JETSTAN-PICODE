"""Tests for jetstan_agent.arduino_provision.

subprocess/apt calls are mocked (this dev environment has no real apt or
root). Download is mocked at the network boundary (_download) only - the
archive it "downloads" is a REAL tar.gz built in each test with the
actual tarfile module, and checksum verification runs against its real
SHA-256, so extraction and checksum-mismatch detection are exercised as
real behavior, not just asserted-was-called mocks.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from jetstan_agent import arduino_provision


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


# ---- avrdude ----


def test_ensure_avrdude_installed_is_a_no_op_when_already_present(mocker) -> None:
    mocker.patch.object(arduino_provision, "is_avrdude_installed", return_value=True)
    run = mocker.patch.object(arduino_provision.subprocess, "run")

    arduino_provision.ensure_avrdude_installed()

    run.assert_not_called()


def test_ensure_avrdude_installed_runs_apt_when_missing(mocker) -> None:
    mocker.patch.object(
        arduino_provision, "is_avrdude_installed", side_effect=[False, True]
    )
    run = mocker.patch.object(
        arduino_provision.subprocess,
        "run",
        side_effect=[_completed(0), _completed(0), _completed(0, stdout="avrdude version 6.3\n")],
    )

    arduino_provision.ensure_avrdude_installed()

    commands = [call.args[0] for call in run.call_args_list]
    assert ["apt-get", "update"] in commands
    assert ["apt-get", "install", "-y", "avrdude"] in commands


def test_ensure_avrdude_installed_raises_when_apt_fails(mocker) -> None:
    mocker.patch.object(arduino_provision, "is_avrdude_installed", return_value=False)
    mocker.patch.object(
        arduino_provision.subprocess,
        "run",
        side_effect=[_completed(0), _completed(1, stderr="Unable to locate package avrdude")],
    )

    with pytest.raises(arduino_provision.ProvisionError, match="Unable to locate package"):
        arduino_provision.ensure_avrdude_installed()


def test_ensure_avrdude_installed_raises_when_apt_binary_itself_is_missing(mocker) -> None:
    """A host with no apt at all (non-Debian, or a bare dev/CI machine)
    must fail as a ProvisionError, never an uncaught OSError."""
    mocker.patch.object(arduino_provision, "is_avrdude_installed", return_value=False)
    mocker.patch.object(
        arduino_provision.subprocess, "run", side_effect=FileNotFoundError("apt-get")
    )

    with pytest.raises(arduino_provision.ProvisionError, match="could not run command"):
        arduino_provision.ensure_avrdude_installed()


def test_ensure_avrdude_installed_raises_when_install_reports_success_but_binary_missing(mocker) -> None:
    mocker.patch.object(arduino_provision, "is_avrdude_installed", side_effect=[False, False])
    mocker.patch.object(
        arduino_provision.subprocess, "run", side_effect=[_completed(0), _completed(0)]
    )

    with pytest.raises(arduino_provision.ProvisionError, match="still not on PATH"):
        arduino_provision.ensure_avrdude_installed()


def test_ensure_avrdude_installed_raises_when_binary_does_not_identify_itself(mocker) -> None:
    mocker.patch.object(arduino_provision, "is_avrdude_installed", side_effect=[False, True])
    mocker.patch.object(
        arduino_provision.subprocess,
        "run",
        side_effect=[_completed(0), _completed(0), _completed(1, stdout="command not recognized")],
    )

    with pytest.raises(arduino_provision.ProvisionError, match="does not identify itself"):
        arduino_provision.ensure_avrdude_installed()


# ---- arduino-cli: architecture mapping ----


@pytest.mark.parametrize(
    ("machine", "expected"),
    [
        ("aarch64", "arduino-cli_0.35.3_Linux_ARM64.tar.gz"),
        ("armv7l", "arduino-cli_0.35.3_Linux_ARMv7.tar.gz"),
        ("x86_64", "arduino-cli_0.35.3_Linux_64bit.tar.gz"),
    ],
)
def test_release_asset_name_maps_known_architectures(machine, expected) -> None:
    assert arduino_provision._release_asset_name("0.35.3", machine) == expected


def test_release_asset_name_rejects_unknown_architecture() -> None:
    with pytest.raises(arduino_provision.ProvisionError, match="No known arduino-cli release asset"):
        arduino_provision._release_asset_name("0.35.3", "riscv64")


# ---- arduino-cli: download + checksum + extraction, against real bytes ----


def _build_real_release_fixture(tmp_path: Path, *, version: str, machine: str, binary_content: bytes):
    """Builds a real tar.gz (with a real 'arduino-cli' member) and its
    real matching checksums.txt, exactly like what would actually be
    downloaded from GitHub - returns (archive_path, checksums_path,
    asset_name)."""
    asset_name = arduino_provision._release_asset_name(version, machine)
    archive_path = tmp_path / asset_name
    with tarfile.open(archive_path, "w:gz") as tar:
        binary_path = tmp_path / "arduino-cli-content"
        binary_path.write_bytes(binary_content)
        tar.add(binary_path, arcname="arduino-cli")

    checksum = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksums_path = tmp_path / f"arduino-cli_{version}_checksums.txt"
    checksums_path.write_text(f"{checksum}  {asset_name}\ndeadbeef  some-other-file.tar.gz\n")

    return archive_path, checksums_path, asset_name


def test_ensure_arduino_cli_installed_uses_the_real_confirmed_url_shape(mocker) -> None:
    """Regression test for two real bugs caught by live-network
    verification against github.com on 2026-08-12: (1) the release TAG
    is 'v'-prefixed (e.g. 'v1.5.1') even though asset filenames are not,
    and (2) the checksums file is named '<version>-checksums.txt' - no
    'arduino-cli_' prefix, hyphen not underscore - a different pattern
    than the archive assets. Both were wrong in an earlier version of
    this module and would have 404'd on every single real install."""
    version = "1.5.1"
    mocker.patch("jetstan_agent.arduino_provision.platform.machine", return_value="aarch64")
    mocker.patch.object(arduino_provision, "is_arduino_cli_installed", return_value=False)
    downloaded_urls: list[str] = []

    def fake_download(url: str, dest: Path) -> None:
        downloaded_urls.append(url)
        raise arduino_provision.ProvisionError("stop here - only the URLs matter for this test")

    mocker.patch.object(arduino_provision, "_download", side_effect=fake_download)

    with pytest.raises(arduino_provision.ProvisionError):
        arduino_provision.ensure_arduino_cli_installed(version=version)

    assert downloaded_urls == [
        f"https://github.com/arduino/arduino-cli/releases/download/v{version}/"
        f"arduino-cli_{version}_Linux_ARM64.tar.gz"
    ]


def test_ensure_arduino_cli_installed_is_a_no_op_when_already_present(mocker) -> None:
    mocker.patch.object(arduino_provision, "is_arduino_cli_installed", return_value=True)
    download = mocker.patch.object(arduino_provision, "_download")

    arduino_provision.ensure_arduino_cli_installed()

    download.assert_not_called()


def test_ensure_arduino_cli_installed_downloads_verifies_and_installs(tmp_path, mocker) -> None:
    """End-to-end against real archive bytes: builds a genuine tar.gz +
    checksums.txt fixture, verifies the installed file's actual content
    matches what was inside the (fake, but real-format) archive."""
    version = "0.35.3"
    machine = "aarch64"
    fixture_source = tmp_path / "fixture_source"
    fixture_source.mkdir()
    archive_path, checksums_path, asset_name = _build_real_release_fixture(
        fixture_source, version=version, machine=machine, binary_content=b"#!/bin/sh\necho fake-arduino-cli\n"
    )

    mocker.patch("jetstan_agent.arduino_provision.platform.machine", return_value=machine)
    mocker.patch.object(
        arduino_provision,
        "is_arduino_cli_installed",
        side_effect=[False, True],  # not installed yet -> installed after this call
    )

    def fake_download(url: str, dest: Path) -> None:
        if url.endswith(asset_name):
            dest.write_bytes(archive_path.read_bytes())
        elif url.endswith("checksums.txt"):
            dest.write_bytes(checksums_path.read_bytes())
        else:
            raise AssertionError(f"unexpected download URL: {url}")

    mocker.patch.object(arduino_provision, "_download", side_effect=fake_download)
    mocker.patch.object(
        arduino_provision.subprocess,
        "run",
        return_value=_completed(0, stdout="arduino-cli  Version: 0.35.3\n"),
    )

    install_dir = tmp_path / "install_bin"
    arduino_provision.ensure_arduino_cli_installed(version=version, install_dir=install_dir)

    installed_binary = install_dir / "arduino-cli"
    assert installed_binary.read_bytes() == b"#!/bin/sh\necho fake-arduino-cli\n"
    if sys.platform != "win32":
        # chmod bits aren't meaningfully comparable on NTFS - this is the
        # real production target (Raspberry Pi OS), covered where it
        # actually matters.
        assert installed_binary.stat().st_mode & 0o777 == 0o755


def test_ensure_arduino_cli_installed_raises_on_checksum_mismatch(tmp_path, mocker) -> None:
    version = "0.35.3"
    machine = "aarch64"
    archive_path, checksums_path, asset_name = _build_real_release_fixture(
        tmp_path, version=version, machine=machine, binary_content=b"original content"
    )
    # Tamper with the archive AFTER its checksum was computed - simulates
    # a corrupted download or a mismatched/compromised artifact.
    archive_path.write_bytes(b"tampered bytes, does not match the published checksum")

    mocker.patch("jetstan_agent.arduino_provision.platform.machine", return_value=machine)
    mocker.patch.object(arduino_provision, "is_arduino_cli_installed", return_value=False)

    def fake_download(url: str, dest: Path) -> None:
        if url.endswith(asset_name):
            dest.write_bytes(archive_path.read_bytes())
        else:
            dest.write_bytes(checksums_path.read_bytes())

    mocker.patch.object(arduino_provision, "_download", side_effect=fake_download)

    with pytest.raises(arduino_provision.ProvisionError, match="checksum mismatch"):
        arduino_provision.ensure_arduino_cli_installed(version=version, install_dir=tmp_path / "bin")

    assert not (tmp_path / "bin" / "arduino-cli").exists()


def test_ensure_arduino_cli_installed_raises_when_download_fails(mocker) -> None:
    """Exercises _download's own OSError -> ProvisionError conversion for
    real (via urlopen), not by mocking _download itself away."""
    mocker.patch("jetstan_agent.arduino_provision.platform.machine", return_value="aarch64")
    mocker.patch.object(arduino_provision, "is_arduino_cli_installed", return_value=False)
    mocker.patch.object(
        arduino_provision.urllib.request,
        "urlopen",
        side_effect=OSError("Name or service not known"),
    )

    with pytest.raises(arduino_provision.ProvisionError, match="Name or service not known"):
        arduino_provision.ensure_arduino_cli_installed()


def test_ensure_arduino_cli_installed_raises_for_unsupported_architecture(mocker) -> None:
    mocker.patch("jetstan_agent.arduino_provision.platform.machine", return_value="riscv64")
    mocker.patch.object(arduino_provision, "is_arduino_cli_installed", return_value=False)

    with pytest.raises(arduino_provision.ProvisionError, match="No known arduino-cli release asset"):
        arduino_provision.ensure_arduino_cli_installed()


def test_expected_checksum_raises_when_asset_not_listed(tmp_path) -> None:
    checksums_path = tmp_path / "checksums.txt"
    checksums_path.write_text("deadbeef  some-other-file.tar.gz\n")

    with pytest.raises(arduino_provision.ProvisionError, match="not listed"):
        arduino_provision._expected_checksum(checksums_path, "arduino-cli_0.35.3_Linux_ARM64.tar.gz")
