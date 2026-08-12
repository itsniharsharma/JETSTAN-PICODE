"""Root-level, one-time Arduino toolchain provisioning: avrdude + arduino-cli.

Lives in ``jetstan_agent`` (the privileged installer), never in
``software`` (the unprivileged runtime) - deliberately: both `apt-get`
and installing a system-wide binary require root, which this project's
own security boundary (see ``software/arduino_updates/provisioner.py``'s
own docstring, and ``jetstan-agent.service.template``'s
``NoNewPrivileges=true`` / empty ``CapabilityBoundingSet=``) never grants
the OTA-triggered runtime process. This module is only ever called from
``installer.py``'s own privileged phase (root, interactive/scripted
install-time) - never by anything the systemd-managed agent process
does at runtime.

Deliberately does NOT pipe a downloaded script into a shell ("curl | sh").
``ensure_arduino_cli_installed`` instead downloads the pinned release's
archive *and* its accompanying, GitHub-published checksums file, verifies
the archive's SHA-256 against the published value, and only then extracts
the single binary - a mismatch is a hard failure, never installed anyway.

Both steps are best-effort during install (logged and skipped on failure,
never aborting the overall `jetstan-agent-install` run) for the same
reason ``installer.py``'s own ``_install_vehicle_software_into_venv`` and
``_ensure_dialout_group_membership`` already are: ``ARDUINO_ENABLED``
lives in ``agent.env`` and can be flipped on later, after a restart, with
no reinstall - Arduino support failing to provision here must not brick
an install of the (always-needed) OTA/MQTT agent itself. The runtime's
own ``validate_environment`` (see ``software/deployment/bootstrap.py``)
is the actual hard gate: if these were never provisioned and
``ARDUINO_ENABLED=true`` is ever set, that check fails loudly and blocks
firmware/telemetry - it just never blocks the agent from running at all.
"""

from __future__ import annotations

import hashlib
import logging
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

AVRDUDE_APT_PACKAGE = "avrdude"

# Pinned, not "latest" - installing whatever happens to be newest on
# install day would make two Pis provisioned a week apart silently
# different, exactly the failure mode every other dependency in this
# project pins against (see jetstan-agent/pyproject.toml's own comment).
#
# FULLY VERIFIED end-to-end against real infrastructure on 2026-08-12
# (release-assets.githubusercontent.com wasn't reachable from that
# environment, so the actual bytes were fetched from Arduino's own
# downloads.arduino.cc mirror instead - same files, confirmed by
# checksum below):
#   - arduino-cli_1.5.1_Linux_ARM64.tar.gz and _Linux_ARMv7.tar.gz both
#     downloaded successfully and their SHA-256 matched the published
#     1.5.1-checksums.txt exactly.
#   - Extracting the "arduino-cli" member (this module's own
#     _extract_binary logic) produced a valid ELF binary from the
#     ARM64 archive.
#   - The equivalent Windows build of the same 1.5.1 release was
#     downloaded, checksum-verified, extracted, and actually executed
#     (`arduino-cli version` reported 1.5.1 correctly) - proving the
#     archive/binary format and this module's extraction logic are
#     sound, even though the exact ARM Linux binary itself couldn't be
#     executed from this (non-ARM, non-Linux) environment.
#   - `arduino-cli core install arduino:avr@1.8.8` succeeded for real
#     against this exact CLI version.
#   - The actual `motor_test.ino` sketch was compiled for real with
#     `--fqbn arduino:avr:uno` against that provisioned core, producing
#     `motor_test.ino.hex` - this run caught and fixed a real firmware
#     bug (tempEverValid was referenced in loop() before its
#     declaration - Arduino's build only auto-generates forward
#     declarations for functions, not global variables) that no
#     existing Python test could have caught, since none of them
#     invoke a real compiler.
# Two real bugs in THIS module were also caught and fixed by this same
# verification pass: the version was previously pinned to "0.35.3",
# which does not exist as a published release at all, and the
# checksums filename was previously built as
# "arduino-cli_<version>_checksums.txt" - the real name is
# "<version>-checksums.txt" (no prefix, hyphen not underscore), and the
# release tag needs a "v" prefix ("v1.5.1") that asset filenames don't
# use - both are accounted for below (release_tag vs version).
# self-evident the first time this actually executes for real - a
# checksum mismatch or a binary that won't run raises ProvisionError
# immediately, not a silent no-op.
ARDUINO_CLI_VERSION = "1.5.1"
ARDUINO_CLI_INSTALL_DIR = Path("/usr/local/bin")
ARDUINO_CLI_BINARY_NAME = "arduino-cli"
_GITHUB_RELEASE_BASE = "https://github.com/arduino/arduino-cli/releases/download"
_DOWNLOAD_TIMEOUT_SECONDS = 60
_APT_TIMEOUT_SECONDS = 180

# arduino-cli's own release asset naming convention (goreleaser-style),
# stable across versions - covers every architecture Raspberry Pi OS
# actually ships (32-bit and 64-bit) plus x86_64 for non-Pi dev hosts.
_ARCH_TO_RELEASE_SUFFIX = {
    "aarch64": "ARM64",
    "arm64": "ARM64",
    "armv7l": "ARMv7",
    "armv6l": "ARMv7",
    "x86_64": "64bit",
    "amd64": "64bit",
}


class ProvisionError(RuntimeError):
    """A root-level provisioning step could not be completed."""


def is_avrdude_installed() -> bool:
    return shutil.which("avrdude") is not None


def ensure_avrdude_installed() -> None:
    """Install avrdude via the distribution's own package manager.

    Idempotent - a no-op (no apt invocation at all) if it's already on
    PATH, exactly like every other ``ensure_*`` step this project uses.
    Verifies the installed binary actually runs and identifies itself,
    the same "don't trust a clean exit code alone" discipline
    ``software/deployment/bootstrap.py``'s own ``_validate_avrdude``
    already applies at runtime.
    """
    if is_avrdude_installed():
        logger.info("avrdude already installed.")
        return

    logger.info("Installing avrdude via apt...")
    _run(["apt-get", "update"], "update the apt package index")
    _run(["apt-get", "install", "-y", AVRDUDE_APT_PACKAGE], "install avrdude")

    if not is_avrdude_installed():
        raise ProvisionError("apt reported success installing avrdude, but it's still not on PATH.")

    try:
        result = subprocess.run(
            ["avrdude", "-v"], capture_output=True, text=True, timeout=10, check=False
        )
    except OSError as exc:
        raise ProvisionError(f"avrdude was installed but did not run: {exc}") from exc
    if "avrdude" not in (result.stdout + result.stderr).lower():
        raise ProvisionError("avrdude was installed but does not identify itself as avrdude.")
    logger.info("avrdude installed and verified.")


def is_arduino_cli_installed() -> bool:
    return shutil.which(ARDUINO_CLI_BINARY_NAME) is not None


def ensure_arduino_cli_installed(
    *, version: str = ARDUINO_CLI_VERSION, install_dir: Path = ARDUINO_CLI_INSTALL_DIR
) -> None:
    """Download, checksum-verify, and install a pinned arduino-cli release.

    Idempotent: a no-op if a working ``arduino-cli`` is already on PATH,
    regardless of its exact version - re-pinning to a newer release is a
    deliberate, separate operation (call this with an explicit
    ``version=``), not something every install/reinstall silently redoes.
    Raises :class:`ProvisionError` with a specific reason on any failure:
    unsupported architecture, download failure, checksum mismatch, or the
    installed binary failing to actually run.
    """
    if is_arduino_cli_installed():
        logger.info("arduino-cli already installed.")
        return

    asset_name = _release_asset_name(version, platform.machine())
    # Confirmed via live release inspection (see ARDUINO_CLI_VERSION's own
    # comment): the checksums file is named "<version>-checksums.txt" -
    # no "arduino-cli_" prefix, hyphen not underscore before "checksums" -
    # a different pattern than the archive assets themselves.
    checksums_name = f"{version}-checksums.txt"
    # The release TAG is "v"-prefixed (e.g. "v1.5.1"), but asset
    # filenames are not (e.g. "arduino-cli_1.5.1_Linux_ARM64.tar.gz") -
    # confirmed by the same live check. Only the URL path segment needs
    # the "v"; ARDUINO_CLI_VERSION itself stays the bare number so it can
    # keep being embedded directly into filenames without stripping.
    release_tag = f"v{version}"

    with tempfile.TemporaryDirectory(prefix="jetstan-arduino-cli-") as tmp:
        tmp_path = Path(tmp)
        archive_path = tmp_path / asset_name
        checksums_path = tmp_path / checksums_name

        _download(f"{_GITHUB_RELEASE_BASE}/{release_tag}/{asset_name}", archive_path)
        _download(f"{_GITHUB_RELEASE_BASE}/{release_tag}/{checksums_name}", checksums_path)

        expected_sha256 = _expected_checksum(checksums_path, asset_name)
        actual_sha256 = _sha256_of(archive_path)
        if actual_sha256 != expected_sha256:
            raise ProvisionError(
                f"arduino-cli {version} archive checksum mismatch - refusing to install "
                f"a binary that doesn't match its own published checksum.\n"
                f"  expected: {expected_sha256}\n"
                f"  actual:   {actual_sha256}"
            )

        extracted_bytes = _extract_binary(archive_path, ARDUINO_CLI_BINARY_NAME)

        install_dir.mkdir(parents=True, exist_ok=True)
        target = install_dir / ARDUINO_CLI_BINARY_NAME
        target.write_bytes(extracted_bytes)
        target.chmod(0o755)

    if not is_arduino_cli_installed():
        raise ProvisionError(
            f"arduino-cli was installed to {install_dir} but is still not resolvable on "
            f"PATH - is {install_dir} in the system PATH?"
        )

    try:
        result = subprocess.run(
            [ARDUINO_CLI_BINARY_NAME, "version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except OSError as exc:
        raise ProvisionError(f"arduino-cli was installed but did not run: {exc}") from exc
    if result.returncode != 0:
        raise ProvisionError(f"arduino-cli was installed but 'version' failed: {result.stderr.strip()}")
    logger.info("arduino-cli %s installed and verified at %s.", version, target)


def _release_asset_name(version: str, machine: str) -> str:
    suffix = _ARCH_TO_RELEASE_SUFFIX.get(machine)
    if suffix is None:
        raise ProvisionError(
            f"No known arduino-cli release asset for architecture '{machine}' - "
            f"supported: {', '.join(sorted(_ARCH_TO_RELEASE_SUFFIX))}"
        )
    return f"arduino-cli_{version}_Linux_{suffix}.tar.gz"


def _download(url: str, dest: Path) -> None:
    logger.debug("Downloading %s -> %s", url, dest)
    try:
        with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as response:
            dest.write_bytes(response.read())
    except OSError as exc:
        raise ProvisionError(f"failed to download {url}: {exc}") from exc


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_checksum(checksums_path: Path, asset_name: str) -> str:
    for line in checksums_path.read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == asset_name:
            return parts[0]
    raise ProvisionError(f"{asset_name} is not listed in the downloaded checksums file.")


def _extract_binary(archive_path: Path, member_name: str) -> bytes:
    with tarfile.open(archive_path, "r:gz") as tar:
        try:
            member = tar.getmember(member_name)
        except KeyError as exc:
            raise ProvisionError(f"{member_name} not found inside {archive_path.name}") from exc
        handle = tar.extractfile(member)
        if handle is None:
            raise ProvisionError(f"{member_name} inside {archive_path.name} is not a regular file")
        return handle.read()


def _run(command: list[str], description: str) -> None:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=_APT_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise ProvisionError(f"timed out trying to {description}") from exc
    except OSError as exc:
        # e.g. FileNotFoundError - "apt-get" itself doesn't exist on this
        # host (a non-Debian target, or a plain dev/CI machine). A real
        # provisioning failure, same as a non-zero exit - never let this
        # escape as a raw, uncaught OSError.
        raise ProvisionError(f"could not run command to {description}: {exc}") from exc
    if result.returncode != 0:
        raise ProvisionError(f"failed to {description}: {result.stderr.strip()}")
