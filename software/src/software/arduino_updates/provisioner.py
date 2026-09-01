"""Ensures the host's MCU toolchain is ready before ``compiler.py`` needs it.

Deliberately draws a hard line between two different kinds of "missing
dependency", and never blurs them:

1. The ``arduino-cli`` binary itself, and ``avrdude``. Both require root
   to install on the current development target (``apt install avrdude``;
   ``arduino-cli``'s own installer writes to a system-wide bindir) - and
   this process runs as the unprivileged, capability-stripped ``jetstan``
   user (see ``jetstan-agent.service.template``: ``NoNewPrivileges=true``,
   empty ``CapabilityBoundingSet=``/``AmbientCapabilities=``). It has no
   path to become root, and this module never tries to fake one - no
   ``sudo``, no fetching-and-executing an installer script over the
   network at deploy time. Both remain a one-time, human-run host
   provisioning step (see ``jetstan-agent/INSTALL.md``), exactly as
   ``compiler.py``'s own ``_require_arduino_cli`` and ``flasher.py``'s
   ``_require_avrdude`` already established - this module only checks
   for them, same as those two always have, and fails with a clear,
   actionable reason if either is absent.

2. The Arduino *core* (e.g. ``arduino:avr``) - a package ``arduino-cli``
   installs into its own data directory, which is already ``jetstan``-
   owned (``ArduinoConfig.arduino_cli_config_file``'s parent, under
   ``StateDirectory=jetstan``). No root, no system-wide change, no
   different in kind from ``deployment/dependencies.py``'s
   ``ensure_pyserial_installed()`` already installing its own one pip
   package at runtime. This *is* safe to automate, and is exactly what
   this module does - idempotently: already-correct is a fast no-op,
   missing gets installed once, and it is never blindly reinstalled on
   every OTA-triggered restart.

``get_provisioner(family)`` mirrors ``flasher.py``'s own
``get_flasher(family)``/``FLASHERS`` registry pattern exactly, for the
same reason: today there is exactly one MCU family (AVR, via
``arduino-cli``); a future production MCU gets its own
``ToolchainProvisioner`` registered the same way a future board family
already gets its own ``BoardFlasher`` - nothing calling
``ensure_arduino_toolchain()`` needs to change either way.
"""

from __future__ import annotations

import abc
import json
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from software.arduino_updates.compiler import build_subprocess_env
from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import ToolchainError, UnsupportedBoardError

logger = logging.getLogger(__name__)

# Only the two genuinely network-dependent operations below get retried -
# "core list"/"version" are answered entirely from arduino-cli's own local
# index cache and never need this: see _run vs _run_with_retry. Bounded
# (not indefinite) so a Pi that boots with no network at all still fails
# the bootstrap task within a predictable window - see bootstrap.py's own
# docstring on why a mandatory-but-unreachable dependency must fail
# loudly, not hang the DAG forever.
_NETWORK_RETRY_ATTEMPTS = 3
_NETWORK_RETRY_DELAY_SECONDS = 3

_ARDUINO_CLI_NOT_FOUND_HELP = (
    "This is a one-time, root-level host provisioning step this software "
    "deliberately never performs itself - an OTA-triggered process must "
    "never self-elevate or install system-level tooling. Fix: follow the "
    "'Arduino toolchain' section of jetstan-agent/INSTALL.md once, on this host."
)


@dataclass(frozen=True)
class ProvisionResult:
    """Outcome of one :func:`ToolchainProvisioner.ensure_ready` call."""

    action: str  # "already_ready" | "installed_core"
    detail: str


class ToolchainProvisioner(abc.ABC):
    """MCU-family-specific toolchain provisioning."""

    @abc.abstractmethod
    def ensure_ready(self, config: ArduinoConfig) -> ProvisionResult:
        """Ensure this family's toolchain is present and ready to use.

        Raises :class:`~software.arduino_updates.exceptions.ToolchainError`
        if it can't be, whether or not that's something this call could
        fix itself. Idempotent: calling this 1 time or 100 times leaves
        the host in the same valid state, and never repeats work that
        was already done.
        """


class ArduinoAVRProvisioner(ToolchainProvisioner):
    """Provisions the ``arduino:avr`` core for arduino-cli - see this
    module's own docstring for exactly what is, and is not, automated."""

    def ensure_ready(self, config: ArduinoConfig) -> ProvisionResult:
        arduino_cli = _resolve(config.arduino_cli_path)
        if arduino_cli is None:
            raise ToolchainError(
                f"arduino-cli is not installed on this host.\n"
                f"  Configured path: {config.arduino_cli_path}\n"
                f"  {_ARDUINO_CLI_NOT_FOUND_HELP}"
            )

        avrdude = _resolve(config.avrdude_path)
        if avrdude is None:
            raise ToolchainError(
                f"avrdude is not installed on this host.\n"
                f"  Configured path: {config.avrdude_path}\n"
                "  Requires root (sudo apt install avrdude) - deliberately not "
                "performed by this software; see jetstan-agent/INSTALL.md."
            )

        if config.cli_min_version is not None:
            self._check_cli_version(arduino_cli, config)

        platform = _platform_id(config.board_profile.fqbn)
        installed_version = self._installed_core_version(arduino_cli, config, platform)

        if installed_version is not None and (
            config.core_version is None or installed_version == config.core_version
        ):
            detail = f"{platform}=={installed_version} already installed, avrdude present"
            logger.info("Arduino toolchain ready: %s", detail)
            return ProvisionResult(action="already_ready", detail=detail)

        target = f"{platform}@{config.core_version}" if config.core_version else platform
        logger.info(
            "Arduino core %s %s - installing %s...",
            platform,
            "is missing"
            if installed_version is None
            else f"is at {installed_version}, want {config.core_version}",
            target,
        )
        self._run_with_retry(arduino_cli, config, ["core", "update-index"])
        result = self._run_with_retry(arduino_cli, config, ["core", "install", target])
        if result.returncode != 0:
            raise ToolchainError(
                f"Failed to install Arduino core {target}.\n"
                f"  arduino-cli path: {arduino_cli}\n"
                f"  Installation path: {config.arduino_cli_config_file.parent}\n"
                f"  Reason: {result.stderr.strip()[:300] or '(no output)'}\n"
                f"  (retried {_NETWORK_RETRY_ATTEMPTS}x - if this is a network outage, "
                "this will succeed automatically on a later restart once connectivity "
                "returns; nothing else is blocked in the meantime except firmware "
                "compile/flash/telemetry for this boot.)"
            )

        installed_version = self._installed_core_version(arduino_cli, config, platform)
        if installed_version is None or (
            config.core_version is not None and installed_version != config.core_version
        ):
            raise ToolchainError(
                f"arduino-cli reported success installing {target}, but {platform} still "
                f"isn't confirmed installed at the expected version "
                f"(found: {installed_version or 'not found'})."
            )

        detail = f"installed {platform}=={installed_version}"
        logger.info("Arduino toolchain provisioned: %s", detail)
        return ProvisionResult(action="installed_core", detail=detail)

    def _check_cli_version(self, arduino_cli: str, config: ArduinoConfig) -> None:
        result = self._run(arduino_cli, config, ["version", "--format", "json"])
        cli_version = None
        if result.returncode == 0:
            try:
                cli_version = json.loads(result.stdout).get("VersionString")
            except json.JSONDecodeError:
                cli_version = None

        if cli_version is None or _version_tuple(cli_version) < _version_tuple(
            config.cli_min_version
        ):
            raise ToolchainError(
                f"arduino-cli version {cli_version or 'unknown'} does not meet the "
                f"required minimum {config.cli_min_version}.\n"
                f"  arduino-cli path: {arduino_cli}\n"
                "  Upgrading arduino-cli itself requires re-running the one-time host "
                "provisioning step (see jetstan-agent/INSTALL.md) - this software does "
                "not self-upgrade it."
            )

    def _installed_core_version(
        self, arduino_cli: str, config: ArduinoConfig, platform: str
    ) -> str | None:
        result = self._run(arduino_cli, config, ["core", "list", "--format", "json"])
        if result.returncode != 0:
            return None
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            return None
        for entry in data.get("platforms") or []:
            if entry.get("id") == platform:
                return entry.get("installed_version")
        return None

    def _run(
        self, arduino_cli: str, config: ArduinoConfig, args: list[str]
    ) -> subprocess.CompletedProcess:
        command = [arduino_cli, "--config-file", str(config.arduino_cli_config_file), *args]
        logger.debug("Running: %s", " ".join(command))
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=config.compile_timeout_seconds,
            check=False,
            env=build_subprocess_env(config),
        )

    def _run_with_retry(
        self, arduino_cli: str, config: ArduinoConfig, args: list[str]
    ) -> subprocess.CompletedProcess:
        """Same as :meth:`_run`, bounded-retried - for the two operations
        in this class that actually hit the network (index/core download).
        Never retries indefinitely: see this module's own
        _NETWORK_RETRY_ATTEMPTS comment.
        """
        last_result: subprocess.CompletedProcess | None = None
        for attempt in range(1, _NETWORK_RETRY_ATTEMPTS + 1):
            last_result = self._run(arduino_cli, config, args)
            if last_result.returncode == 0:
                return last_result
            logger.warning(
                "arduino-cli %s failed (attempt %d/%d): %s",
                " ".join(args),
                attempt,
                _NETWORK_RETRY_ATTEMPTS,
                last_result.stderr.strip()[:200],
            )
            if attempt < _NETWORK_RETRY_ATTEMPTS:
                time.sleep(_NETWORK_RETRY_DELAY_SECONDS)
        return last_result


def _platform_id(fqbn: str) -> str:
    """``arduino:avr:uno`` -> ``arduino:avr`` - the first two segments of
    an FQBN are the platform arduino-cli's own ``core`` subcommands
    address; no separate config field needed, it's already fully implied
    by ``ARDUINO_BOARD``'s existing profile."""
    return ":".join(fqbn.split(":")[:2])


def _version_tuple(version: str) -> tuple[int, ...]:
    """Best-effort numeric comparison: ``'0.35.3'`` -> ``(0, 35, 3)``.
    Ignores non-numeric suffixes (e.g. ``-rc1``) - good enough for a
    ``>=`` minimum-version check, not a full semver implementation this
    project has no other use for."""
    parts: list[int] = []
    for segment in version.split(".")[:3]:
        digits = ""
        for ch in segment:
            if not ch.isdigit():
                break
            digits += ch
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _resolve(configured_path: str) -> str | None:
    """Existence-only probe - never constructs a command, just answers
    "is this available". ``compiler.py``/``flasher.py`` each do their own
    resolution when actually invoking a tool; this only decides whether
    provisioning can proceed at all."""
    resolved = shutil.which(configured_path)
    if resolved is None and Path(configured_path).is_file():
        resolved = configured_path
    return resolved


PROVISIONERS: dict[str, ToolchainProvisioner] = {
    "avr": ArduinoAVRProvisioner(),
}


def get_provisioner(family: str) -> ToolchainProvisioner:
    """Look up the provisioner registered for ``family`` (e.g. ``"avr"``)."""
    try:
        return PROVISIONERS[family]
    except KeyError as exc:
        raise UnsupportedBoardError(
            f"No toolchain provisioner registered for board family '{family}'; "
            f"known families: {', '.join(sorted(PROVISIONERS))}"
        ) from exc


def ensure_arduino_toolchain(config: ArduinoConfig) -> ProvisionResult:
    """Ensure ``config.board``'s MCU toolchain is ready. Raises
    :class:`~software.arduino_updates.exceptions.ToolchainError` (or
    :class:`~software.arduino_updates.exceptions.UnsupportedBoardError`)
    on failure - this is the version used inside the deployment DAG (see
    ``deployment/pipeline.py``), where the DAG runner itself handles
    catching, logging, and not crashing the caller.
    """
    return get_provisioner(config.board_profile.family).ensure_ready(config)
