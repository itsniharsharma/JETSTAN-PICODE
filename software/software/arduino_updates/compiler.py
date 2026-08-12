"""Compiles the shipped Arduino sketch source via ``arduino-cli``.

Kept inside ``arduino_updates`` (not ``deployment``) because it's
genuinely AVR/Arduino-specific, the same way ``flasher.py`` is - a
future board family gets its own compiler module the same way it gets
its own ``BoardFlasher``.

Deliberately never installs ``arduino-cli`` itself: if it's missing,
that means the Pi never went through the one-time
``sudo jetstan-agent-install`` provisioning step, and this raises a
clear, actionable error instead of trying to self-elevate and install
system packages in response to a remote OTA trigger.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from software.arduino_updates.config import ArduinoConfig
from software.arduino_updates.exceptions import CompileError, FirmwareNotFoundError
from software.arduino_updates.state_store import FingerprintStateStore, atomic_write

logger = logging.getLogger(__name__)

_SOURCE_STATE_FILENAME = "arduino_source.version"
_HASH_CHUNK_SIZE = 65536
# The DAG's own per-task log line (dag.py) stays terse on purpose - this
# is how long a summary is allowed to be before it's truncated there.
# The full, untruncated arduino-cli output is always logged in full
# separately (see the `result.returncode != 0` branch below), never lost.
_ERROR_SUMMARY_MAX_CHARS = 300


@dataclass(frozen=True)
class CompileResult:
    """Outcome of one :func:`compile_sketch` call."""

    hex_path: Path
    skipped: bool


class SourceStateStore(FingerprintStateStore):
    """Persists the fingerprint of the last-compiled sketch source.

    Separate from :class:`~software.arduino_updates.firmware.FirmwareStateStore`,
    which tracks the last-*flashed* ``.hex`` - this one tracks the
    last-*compiled* source, so an unchanged sketch skips the (comparatively
    expensive, log-noisy) ``arduino-cli compile`` step on every single
    OTA-triggered restart, not just the flash step.
    """

    def __init__(self, state_dir: Path) -> None:
        super().__init__(state_dir, _SOURCE_STATE_FILENAME)


def _fingerprint_source(source_dir: Path) -> str:
    """SHA-256 over every file's (relative path, contents), sorted for determinism."""
    digest = hashlib.sha256()
    for file_path in sorted(p for p in source_dir.rglob("*") if p.is_file()):
        digest.update(str(file_path.relative_to(source_dir)).encode())
        with file_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(_HASH_CHUNK_SIZE), b""):
                digest.update(chunk)
    return digest.hexdigest()


def compile_sketch(config: ArduinoConfig) -> CompileResult:
    """Compile ``config.firmware_source`` into ``config.firmware_path``.

    Skips compiling (returns ``skipped=True``) if the source hasn't
    changed since the last successful compile and the previous output
    still exists. Raises :class:`CompileError` if ``arduino-cli`` isn't
    on PATH, the compile itself fails, or it times out.
    """
    # Safe to log in full: nothing on ArduinoConfig is a credential (MQTT
    # auth lives in a separate config class entirely - see config.py).
    # Logged unconditionally, before any check that might raise, so a
    # failure at any step still leaves the resolved configuration visible
    # in the journal, not just the error itself.
    logger.info(
        "Arduino config: enabled=%s board=%s port=%s state_dir=%s firmware_source=%s "
        "firmware_path=%s arduino_cli_path=%s",
        config.enabled,
        config.board,
        config.port,
        config.state_dir,
        config.firmware_source,
        config.firmware_path,
        config.arduino_cli_path,
    )

    if not config.firmware_source.is_dir():
        raise FirmwareNotFoundError(f"Arduino sketch source not found: {config.firmware_source}")

    source_fingerprint = _fingerprint_source(config.firmware_source)
    logger.info(
        "Firmware source: %s (fingerprint %s)", config.firmware_source, source_fingerprint[:12]
    )
    state_store = SourceStateStore(config.state_dir)
    previous_fingerprint = state_store.read()
    if previous_fingerprint == source_fingerprint and config.firmware_path.is_file():
        logger.info(
            "Compile skipped: source fingerprint unchanged since the last build (%s); "
            "output HEX still present at %s.",
            source_fingerprint[:12],
            config.firmware_path,
        )
        return CompileResult(hex_path=config.firmware_path, skipped=True)

    arduino_cli = _require_arduino_cli(config.arduino_cli_path)
    logger.info("Resolved arduino-cli executable: %s", arduino_cli)
    fqbn = config.board_profile.fqbn

    logger.info(
        "Compile started: source changed (previous %s -> current %s), fqbn=%s",
        previous_fingerprint[:12] if previous_fingerprint else "none",
        source_fingerprint[:12],
        fqbn,
    )
    with tempfile.TemporaryDirectory(prefix="jetstan-arduino-build-") as tmp_dir:
        command = [
            arduino_cli,
            # Explicit, not $HOME-derived: the jetstan service account has
            # no home directory (see ArduinoConfig's docstring), so letting
            # arduino-cli fall back to its default $HOME/.arduino15 lookup
            # fails outright instead of just using the wrong location.
            "--config-file",
            str(config.arduino_cli_config_file),
            "compile",
            "--fqbn",
            fqbn,
            str(config.firmware_source),
            "--output-dir",
            tmp_dir,
        ]
        logger.info("Compile command: %s", " ".join(command))
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=config.compile_timeout_seconds,
                check=False,
                env=build_subprocess_env(config),
            )
        except subprocess.TimeoutExpired as exc:
            raise CompileError(
                f"arduino-cli compile did not finish within {config.compile_timeout_seconds}s."
            ) from exc

        if result.returncode != 0:
            # Full output, unabridged, always in the journal - separate
            # from the exception message below, which dag.py folds into
            # its own terse per-task summary line and must stay short.
            logger.error("arduino-cli compile output:\n%s", result.stderr.strip())
            raise CompileError(f"compilation failed: {_summarize(result.stderr)}")

        # arduino-cli names its output <sketch-folder-name>.ino.hex - matching
        # that exact name (rather than globbing "*.hex" and picking one) means
        # this never has to guess if a board profile's build ever produces
        # more than one .hex (e.g. a separate bootloader image).
        expected_name = f"{config.firmware_source.name}.ino.hex"
        produced_path = Path(tmp_dir) / expected_name
        if not produced_path.is_file():
            raise CompileError(
                f"arduino-cli reported success but {expected_name} was not found in {tmp_dir}."
            )

        atomic_write(config.firmware_path, produced_path.read_bytes())

    state_store.write(source_fingerprint)
    logger.info("Compile completed: output HEX at %s (%s)", config.firmware_path, source_fingerprint[:12])
    return CompileResult(hex_path=config.firmware_path, skipped=False)


def build_subprocess_env(config: ArduinoConfig) -> dict[str, str]:
    """Environment for an arduino-cli subprocess, with home-relative
    lookups pinned to a directory ``jetstan`` can actually write to.

    Public (not ``_``-prefixed): shared with ``provisioner.py``, which
    invokes arduino-cli's own ``core`` subcommands under the exact same
    constraint this was written for - rather than a second, drifting copy.

    ``--config-file`` alone is not enough: beyond the settings it
    controls (``directories.data``/``user``/``downloads``), arduino-cli
    (a Go binary) separately resolves things like its build-cache
    directory the way Go's standard library typically does - via
    ``$HOME`` directly in some code paths, or via the XDG base-directory
    variables (``$XDG_CACHE_HOME``/``$XDG_CONFIG_HOME``) in others -
    independent of ``--config-file`` entirely. The ``jetstan`` service
    account has no home directory, so any of these can fail outright
    (confirmed in production: ``mkdir /home/jetstan: permission
    denied``). Rather than chase each individual internal path as it
    surfaces, every one of these lookups is pinned to the same writable
    directory here - the same one INSTALL.md's one-time provisioning
    step already creates and ``chown``s to ``jetstan``.
    """
    home = config.arduino_cli_config_file.parent
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    return env


def _summarize(stderr: str) -> str:
    """A short, single-line summary for the DAG's own terse per-task log.

    GCC-style (and arduino-cli's own) output typically leads with a
    context line - ``sketch.ino: In function 'foo':`` - before the actual
    ``sketch.ino:95:3: error: ...`` line; taking line one blindly would
    surface the context, not the error. The first line actually
    containing ``error:`` is what a human would look at first; everything
    else is already visible in the full log this accompanies (see the
    ``logger.error`` call right before this is used).
    """
    stripped = stderr.strip()
    if not stripped:
        return "arduino-cli exited non-zero with no output - see the full log above"
    lines = stripped.splitlines()
    summary_line = next((line for line in lines if "error:" in line), lines[0])
    if len(summary_line) > _ERROR_SUMMARY_MAX_CHARS:
        return summary_line[:_ERROR_SUMMARY_MAX_CHARS] + "... (see the full log above)"
    return summary_line


def _require_arduino_cli(configured_path: str) -> str:
    resolved = shutil.which(configured_path)
    if resolved is None and Path(configured_path).is_file():
        resolved = configured_path
    if resolved is None:
        raise CompileError(
            f"arduino-cli not found (looked for '{configured_path}' on PATH). "
            "This is a one-time host provisioning step - see INSTALL.md."
        )
    return resolved
