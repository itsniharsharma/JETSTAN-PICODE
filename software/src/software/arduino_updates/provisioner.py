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
import os
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from software.arduino_updates.compiler import build_subprocess_env
from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import (
    ToolchainDeferredError,
    ToolchainError,
    UnsupportedBoardError,
)

logger = logging.getLogger(__name__)

# Only the two genuinely network-dependent operations below get retried -
# "core list"/"version" are answered entirely from arduino-cli's own local
# index cache and never need this: see _run vs _run_with_retry. Bounded
# (not indefinite) within one call - the deployment worker
# (software/deployment/__init__.py) is what retries the whole provisioning
# later, with back-off, so nothing here ever needs to wait forever.
_NETWORK_RETRY_ATTEMPTS = 3
_NETWORK_RETRY_DELAY_SECONDS = 3  # doubled after each failed attempt

# How often a running download is checked for progress (bytes landing in
# arduino-cli's data directory, or new output) - see _run_download.
_PROGRESS_POLL_SECONDS = 5.0
_PROGRESS_LOG_EVERY_SECONDS = 30.0
_CONNECTIVITY_PROBE_TIMEOUT_SECONDS = 5.0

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
        _prepare_for_download(config)
        index = self._run_with_retry(arduino_cli, config, ["core", "update-index"])
        if index.returncode != 0:
            raise ToolchainDeferredError(
                f"Could not refresh the Arduino package index: "
                f"{index.stderr.strip()[:300] or '(no output)'} - will retry automatically."
            )
        result = self._run_with_retry(arduino_cli, config, ["core", "install", target])
        if result.returncode != 0:
            raise ToolchainDeferredError(
                f"Failed to install Arduino core {target}.\n"
                f"  arduino-cli path: {arduino_cli}\n"
                f"  Installation path: {config.arduino_cli_config_file.parent}\n"
                f"  Reason: {result.stderr.strip()[:300] or '(no output)'}\n"
                f"  (retried {_NETWORK_RETRY_ATTEMPTS}x; the deployment worker retries "
                "again automatically, with back-off - nothing else waits on it.)"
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
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=config.compile_timeout_seconds,
                check=False,
                env=build_subprocess_env(config),
            )
        except subprocess.TimeoutExpired as exc:
            # A hung local query (arduino-cli also probes the network on
            # start-up) is a failed result, never an exception that skips
            # every caller's own handling.
            return subprocess.CompletedProcess(
                command, 124, _text(exc.stdout), f"timed out after {exc.timeout}s"
            )

    def _run_with_retry(
        self, arduino_cli: str, config: ArduinoConfig, args: list[str]
    ) -> subprocess.CompletedProcess:
        """:meth:`_run_download`, bounded-retried with a doubling delay -
        for the two operations in this class that actually hit the
        network (index/core download). A stall or timeout is just another
        failed attempt here, never an exception.
        """
        last_result: subprocess.CompletedProcess | None = None
        delay = _NETWORK_RETRY_DELAY_SECONDS
        for attempt in range(1, _NETWORK_RETRY_ATTEMPTS + 1):
            last_result = self._run_download(arduino_cli, config, args)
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
                time.sleep(delay)
                delay *= 2
        return last_result

    def _run_download(
        self, arduino_cli: str, config: ArduinoConfig, args: list[str]
    ) -> subprocess.CompletedProcess:
        """Run a network-bound arduino-cli command, judged by progress
        rather than by a fixed duration.

        A slow link is not a failure: as long as bytes keep landing in
        arduino-cli's data directory (or it keeps printing output), the
        command keeps running. It's only abandoned after
        ``config.download_stall_seconds`` with no progress at all, or past
        the ``config.download_max_seconds`` outer ceiling. Output goes to
        temporary files rather than pipes, so a chatty command can never
        block on a full pipe while this loop is busy measuring.
        """
        command = [arduino_cli, "--config-file", str(config.arduino_cli_config_file), *args]
        logger.info("Running: %s", " ".join(command))
        return run_with_progress_watch(
            command,
            watch_dir=config.arduino_cli_config_file.parent,
            stall_seconds=config.download_stall_seconds,
            max_seconds=config.download_max_seconds,
            env=build_subprocess_env(config),
            label=f"arduino-cli {' '.join(args)}",
        )


def run_with_progress_watch(
    command: list[str],
    *,
    watch_dir: Path,
    stall_seconds: float,
    max_seconds: float,
    env: dict[str, str] | None = None,
    label: str = "command",
) -> subprocess.CompletedProcess:
    """Run ``command`` until it exits, killing it only if it stops making
    progress: no change in the bytes under ``watch_dir`` and no new output
    for ``stall_seconds``, or a total run time past ``max_seconds``. A
    killed run returns exit code 124 with the reason appended to stderr -
    never an exception. Output goes to temporary files, not pipes, so a
    chatty command can't block on a full pipe while this loop measures.
    """
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen(command, stdout=out, stderr=err, env=env)
        except OSError as exc:
            return subprocess.CompletedProcess(command, 127, "", str(exc))

        started = last_progress = last_log = time.monotonic()
        start_bytes = _tree_bytes(watch_dir)
        last_signature: tuple[int, int, int] | None = None
        verdict: str | None = None
        while True:
            try:
                process.wait(timeout=_PROGRESS_POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            data_bytes = _tree_bytes(watch_dir)
            signature = (data_bytes, os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size)
            if signature != last_signature:
                last_signature, last_progress = signature, now
            elif now - last_progress >= stall_seconds:
                verdict = f"stalled: no progress for {stall_seconds:g}s"
            if verdict is None and now - started >= max_seconds:
                verdict = f"exceeded the {max_seconds:g}s ceiling"
            if verdict is not None:
                process.kill()
                process.wait()
                break
            if now - last_log >= _PROGRESS_LOG_EVERY_SECONDS:
                logger.info(
                    "%s still running: %.1f MB downloaded/unpacked so far (%ds).",
                    label,
                    max(0, data_bytes - start_bytes) / 1e6,
                    int(now - started),
                )
                last_log = now

        out.seek(0)
        err.seek(0)
        stdout, stderr = _text(out.read()), _text(err.read())

    if verdict is not None:
        logger.warning("%s killed: %s", label, verdict)
        return subprocess.CompletedProcess(command, 124, stdout, f"{stderr.strip()}\n{verdict}".strip())
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _prepare_for_download(config: ArduinoConfig) -> None:
    """Make a download safe to start, or defer it.

    1. Remove arduino-cli's stale extraction scratch space: an install
       that was killed mid-way leaves its unpacked copy behind in the data
       directory's ``tmp/``, and repeated attempts were found to pile up
       gigabytes on the SD card. Nothing else runs arduino-cli installs
       on this host, and this runs only right before starting one.
    2. Refuse to start if the disk can't hold the core even then.
    3. Defer (not fail) when the download host isn't reachable at all,
       instead of burning minutes on a download that can't work.
    """
    data_root = config.arduino_cli_config_file.parent
    reclaimed = _clean_stale_temp(data_root)
    if reclaimed:
        logger.info("Removed %.1f MB of abandoned arduino-cli temp files.", reclaimed / 1e6)

    probe_dir = data_root if data_root.exists() else config.state_dir
    try:
        free_mb = shutil.disk_usage(probe_dir).free / 1e6
    except OSError:
        free_mb = None
    if free_mb is not None and free_mb < config.min_free_disk_mb:
        raise ToolchainDeferredError(
            f"Only {free_mb:.0f} MB free on {probe_dir}; installing the Arduino core needs at "
            f"least {config.min_free_disk_mb} MB (ARDUINO_MIN_FREE_DISK_MB). Free some space - "
            "this is retried automatically."
        )

    try:
        with socket.create_connection((config.index_host, 443), timeout=_CONNECTIVITY_PROBE_TIMEOUT_SECONDS):
            pass
    except OSError as exc:
        raise ToolchainDeferredError(
            f"{config.index_host}:443 is unreachable ({exc}) - the device looks offline. "
            "The Arduino core install is retried automatically once it's back online."
        ) from exc


def _clean_stale_temp(data_root: Path) -> int:
    """Delete everything inside each ``<data dir>/tmp`` under ``data_root``
    (arduino-cli's extraction scratch space). Returns bytes reclaimed."""
    reclaimed = 0
    for tmp_dir in data_root.glob("*/tmp"):
        if not tmp_dir.is_dir():
            continue
        for entry in tmp_dir.iterdir():
            size = _tree_bytes(entry) if entry.is_dir() else _file_bytes(entry)
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            except OSError:
                logger.warning("Could not remove stale arduino-cli temp entry %s.", entry)
                continue
            reclaimed += size
    return reclaimed


def _tree_bytes(root: Path) -> int:
    """Total size of the files under ``root`` (0 if it doesn't exist) -
    the progress signal for a running download/unpack."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            total += _file_bytes(Path(dirpath) / name)
    return total


def _file_bytes(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def _text(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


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
