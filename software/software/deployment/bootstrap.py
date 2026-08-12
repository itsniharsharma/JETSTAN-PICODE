"""The DAG's true root stage: reconcile, then validate, the host environment.

Two separate concerns, deliberately not merged into one task:

``bootstrap_environment`` *does* things - the same small set of things
this project has always been willing to automate at runtime, as the
unprivileged, capability-stripped ``jetstan`` user (see
``jetstan-agent.service.template``: ``NoNewPrivileges=true``, empty
``CapabilityBoundingSet=``/``AmbientCapabilities=``): installing this
package's own optional pure-Python dependency (``dependencies.py``),
provisioning the Arduino core into its own already-``jetstan``-owned data
directory (``provisioner.py``), and creating/using ``state_dir``. It never
installs system packages, never touches ``apt``, never needs root - the
same boundary ``compiler.py``, ``flasher.py``, and ``provisioner.py``
already each individually documented; this module draws no new line, it
just gives the existing line a single, explicit place to be exercised
first, for the whole stack, before anything hardware-facing runs.

``validate_environment`` *checks* things - it installs and repairs
nothing. Its only job is to confirm bootstrap's work (and anything a
one-time human provisioning step was supposed to have done - see
``INSTALL.md``) actually holds, and to raise loudly, with a specific
reason, if it doesn't. Both are registered as ``critical=True`` DAG tasks
(see ``pipeline.py``) - a failure in either one blocks every downstream
task (compile, flash, telemetry, vehicle activation) via ``dag.py``'s
existing critical-failure propagation. Nothing new needed there: this
module supplies the checks, ``dag.py`` already supplies the "a partially
configured system must not proceed" guarantee.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from software.arduino_updates.config import ArduinoConfig

logger = logging.getLogger(__name__)

# Mirrors pyproject.toml's own `requires-python = ">=3.11"` - checked at
# runtime too, not just at install time, since an already-installed venv
# doesn't stop existing if the interpreter it was built against was
# somehow swapped out from under it.
MIN_PYTHON_VERSION = (3, 11)

_STATE_DIR_WRITE_PROBE_NAME = ".bootstrap_write_probe"


class BootstrapError(RuntimeError):
    """The environment could not be reconciled into a runnable state."""


class ValidationError(RuntimeError):
    """The environment was reconciled but failed validation.

    Raised with every problem found, not just the first - the DAG task
    only gets one failure message in its log line, and a human fixing a
    freshly-provisioned Pi benefits far more from the full list than from
    fixing one problem, restarting, and discovering the next.
    """


@dataclass(frozen=True)
class BootstrapResult:
    """Outcome of one :func:`bootstrap_environment` call."""

    detail: str


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of one :func:`validate_environment` call."""

    detail: str


def bootstrap_environment(config: ArduinoConfig) -> BootstrapResult:
    """Reconcile the host environment: install/prepare what this
    unprivileged process is actually allowed to install or prepare.

    Idempotent - already-correct is a fast no-op for every step here
    (each delegates to a helper that already makes that exact guarantee:
    ``ensure_pyserial_installed``, ``ensure_arduino_toolchain``). Raises
    :class:`BootstrapError` if a step that's supposed to be automatable
    fails outright (as opposed to *validation* failing, which is
    :func:`validate_environment`'s job, not this function's).
    """
    steps: list[str] = [_ensure_state_dir(config.state_dir)]

    if config.enabled:
        steps.append(_ensure_pyserial())
        steps.append(_ensure_toolchain(config))

    detail = "; ".join(steps)
    logger.info("Environment bootstrap: PASS (%s)", detail)
    return BootstrapResult(detail=detail)


def validate_environment(config: ArduinoConfig) -> ValidationResult:
    """Strictly validate the environment :func:`bootstrap_environment`
    (and, for what it deliberately never automates, ``INSTALL.md``'s
    one-time human provisioning step) was supposed to leave in place.

    Raises :class:`ValidationError` listing every problem found. This is
    registered as a ``critical=True`` DAG task (see ``pipeline.py``), so
    any failure here stops firmware compilation, flashing, telemetry, and
    vehicle software activation from running at all - a half-configured
    host must never be allowed to silently limp forward and later report
    itself "operational".
    """
    problems: list[str] = []

    _validate_python_version(problems)
    _validate_state_dir_writable(config.state_dir, problems)

    if config.enabled:
        _validate_pyserial_importable(problems)
        _validate_arduino_cli(config, problems)
        _validate_avrdude(config, problems)
        _validate_dialout_group(problems)

    if problems:
        detail = "; ".join(problems)
        logger.error("Environment validation: FAIL (%s)", detail)
        raise ValidationError(detail)

    detail = "Arduino support enabled" if config.enabled else "Arduino support disabled"
    logger.info("Environment validation: PASS (%s)", detail)
    return ValidationResult(detail=detail)


# ---- bootstrap steps (do things) ----


def _ensure_state_dir(state_dir: Path) -> str:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BootstrapError(f"could not create state dir {state_dir}: {exc}") from exc
    return f"state dir ready ({state_dir})"


def _ensure_pyserial() -> str:
    from software.deployment.dependencies import ensure_pyserial_installed

    ensure_pyserial_installed()
    return "pyserial ready"


def _ensure_toolchain(config: ArduinoConfig) -> str:
    from software.arduino_updates.provisioner import ensure_arduino_toolchain

    result = ensure_arduino_toolchain(config)
    return f"arduino toolchain: {result.detail}"


# ---- validation checks (only ever check things) ----


def _validate_python_version(problems: list[str]) -> None:
    if sys.version_info[:2] < MIN_PYTHON_VERSION:
        problems.append(
            f"Python {sys.version_info.major}.{sys.version_info.minor} is below the "
            f"required minimum {'.'.join(map(str, MIN_PYTHON_VERSION))}"
        )


def _validate_state_dir_writable(state_dir: Path, problems: list[str]) -> None:
    probe = state_dir / _STATE_DIR_WRITE_PROBE_NAME
    try:
        probe.write_text("")
        probe.unlink()
    except OSError as exc:
        problems.append(f"state dir {state_dir} is not writable: {exc}")


def _validate_pyserial_importable(problems: list[str]) -> None:
    if importlib.util.find_spec("serial") is None:
        problems.append("pyserial is not importable after bootstrap")


def _validate_arduino_cli(config: ArduinoConfig, problems: list[str]) -> None:
    from software.arduino_updates.provisioner import _platform_id

    resolved = shutil.which(config.arduino_cli_path) or (
        config.arduino_cli_path if Path(config.arduino_cli_path).is_file() else None
    )
    if resolved is None:
        problems.append(
            f"arduino-cli not found (looked for '{config.arduino_cli_path}' on PATH) - "
            "see the 'Arduino toolchain' section of INSTALL.md"
        )
        return

    version_result = _run(
        [resolved, "--config-file", str(config.arduino_cli_config_file), "version", "--format", "json"],
        config,
    )
    if version_result is None or version_result.returncode != 0:
        problems.append("arduino-cli did not respond to 'version' - installation may be broken")
        return

    platform = _platform_id(config.board_profile.fqbn)
    core_result = _run(
        [
            resolved,
            "--config-file",
            str(config.arduino_cli_config_file),
            "core",
            "list",
            "--format",
            "json",
        ],
        config,
    )
    if core_result is None or core_result.returncode != 0:
        problems.append("arduino-cli did not respond to 'core list' - installation may be broken")
        return
    try:
        installed_platforms = {
            entry.get("id") for entry in json.loads(core_result.stdout).get("platforms") or []
        }
    except json.JSONDecodeError:
        problems.append("arduino-cli 'core list' returned unparseable output")
        return
    if platform not in installed_platforms:
        problems.append(
            f"required Arduino core '{platform}' is not installed "
            "(bootstrap_environment should have installed it - check its logs)"
        )


def _validate_avrdude(config: ArduinoConfig, problems: list[str]) -> None:
    resolved = shutil.which(config.avrdude_path) or (
        config.avrdude_path if Path(config.avrdude_path).is_file() else None
    )
    if resolved is None:
        problems.append(
            f"avrdude not found (looked for '{config.avrdude_path}' on PATH) - "
            "see the 'Arduino toolchain' section of INSTALL.md"
        )
        return

    try:
        # avrdude always exits non-zero with no -p/-c (it has no
        # "just print version and exit 0" mode) - this only confirms the
        # binary runs and identifies itself as avrdude, not a same-named
        # unrelated executable earlier on PATH.
        result = subprocess.run(
            [resolved, "-v"], capture_output=True, text=True, timeout=10, check=False
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        problems.append(f"avrdude at {resolved} did not run: {exc}")
        return

    combined = (result.stdout + result.stderr).lower()
    if "avrdude" not in combined:
        problems.append(f"executable at {resolved} does not identify itself as avrdude")


def _validate_dialout_group(problems: list[str]) -> None:
    """Confirm the running process actually has serial-device group access.

    This can only ever be *checked* here, never repaired: granting group
    membership requires root, which this process deliberately never has
    (see this module's own docstring). ``jetstan-agent-install`` already
    performs the actual grant, once, as a one-time root step - this is
    the runtime confirmation that it was actually done, not a substitute
    for it.
    """
    try:
        import grp
        import os
    except ImportError:
        return  # non-POSIX (e.g. local Windows dev) - nothing to check

    try:
        group_ids = os.getgroups()
        dialout_gid = grp.getgrnam("dialout").gr_gid
    except (KeyError, OSError, AttributeError):
        # No 'dialout' group on this host, or os.getgroups() itself isn't
        # available (e.g. local Windows dev) - not this check's problem.
        return

    if dialout_gid not in group_ids:
        problems.append(
            "current process is not a member of the 'dialout' group - "
            "serial device access will fail (see INSTALL.md; "
            "jetstan-agent-install should have added the jetstan user to it)"
        )


def _run(command: list[str], config: ArduinoConfig):
    from software.arduino_updates.compiler import build_subprocess_env

    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=config.compile_timeout_seconds,
            check=False,
            env=build_subprocess_env(config),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
