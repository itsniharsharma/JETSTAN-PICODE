"""Installer entry point: turns `pip install jetstan-agent` into a managed
systemd service.

Every step checks existing state before acting, so running the installer
twice is always safe. If a later step fails, everything this run actually
created is unwound in reverse order (LIFO) via the rollback stack.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
import time
from importlib.resources import files
from pathlib import Path
from typing import Callable

from jetstan_agent import arduino_provision, system_checks
from jetstan_agent._atomic_write import atomic_write
from jetstan_agent.config import DEFAULT_PORT, DEFAULT_TOPIC_UPDATE
from jetstan_agent.logger import configure_logging
from jetstan_agent.service_unit import ServiceUnitConfig, render_unit_file
from jetstan_agent.updater import current_version

try:
    import grp
    import pwd
except ImportError:  # pragma: no cover - grp/pwd are POSIX-only
    grp = None  # type: ignore[assignment]
    pwd = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

SERVICE_NAME = "jetstan-agent"
SERVICE_USER = "jetstan"
SERVICE_GROUP = "jetstan"
DIALOUT_GROUP = "dialout"
OPT_DIR = Path("/opt/jetstan")
VENV_DIR = OPT_DIR / "venv"
# Deliberately a sibling of VENV_DIR, not inside it: `pip install --upgrade
# jetstan-agent` only ever touches files under VENV_DIR's site-packages,
# so this location survives every upgrade untouched - see supervisor.py's
# own docstring for why that matters.
SUPERVISOR_PATH = OPT_DIR / "supervisor.py"
ETC_DIR = Path("/etc/jetstan")
ENV_FILE = ETC_DIR / "agent.env"
UNIT_PATH = Path("/etc/systemd/system/jetstan-agent.service")

START_VERIFY_TIMEOUT_SECONDS = 15
START_VERIFY_POLL_SECONDS = 1
_SUBPROCESS_TIMEOUT_SECONDS = 180


class InstallError(RuntimeError):
    """Raised when an install step fails; triggers rollback."""


class _RollbackStack:
    """Runs undo callables in reverse order if the install fails partway."""

    def __init__(self) -> None:
        self._actions: list[tuple[str, Callable[[], None]]] = []

    def push(self, description: str, undo: Callable[[], None]) -> None:
        self._actions.append((description, undo))

    def unwind(self) -> None:
        for description, undo in reversed(self._actions):
            try:
                logger.warning("Rolling back: %s", description)
                undo()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                logger.exception("Rollback step failed: %s", description)


def build_parser() -> argparse.ArgumentParser:
    """Build the installer's argument parser.

    All arguments are optional: with none given, install behaves exactly
    as before (blank ``agent.env`` template, fill it in by hand). Passing
    the three ``--mqtt-*`` credential flags together writes a working
    config directly, collapsing first-time setup on a fresh Pi into one
    command instead of "install, then SSH back in to edit a file."
    """
    parser = argparse.ArgumentParser(
        prog="jetstan-agent-install",
        description="Install jetstan-agent as a managed systemd service.",
    )
    parser.add_argument("--mqtt-host", help="HiveMQ Cloud host.")
    parser.add_argument("--mqtt-username", help="MQTT username.")
    parser.add_argument(
        "--mqtt-password",
        help="MQTT password. Visible in shell history and 'ps' output while "
        "this command runs - prefer --mqtt-password-stdin when scripting this.",
    )
    parser.add_argument(
        "--mqtt-password-stdin",
        action="store_true",
        help="Read the MQTT password from stdin instead of --mqtt-password "
        "(avoids shell history / process-list exposure).",
    )
    parser.add_argument(
        "--mqtt-port", type=int, default=DEFAULT_PORT, help=f"MQTT port (default: {DEFAULT_PORT})."
    )
    parser.add_argument(
        "--mqtt-topic",
        default=DEFAULT_TOPIC_UPDATE,
        help=f"MQTT update topic (default: {DEFAULT_TOPIC_UPDATE}).",
    )
    return parser


def _resolve_password(args: argparse.Namespace) -> None:
    """Resolve the final password value into ``args.mqtt_password``, in place.

    Keeps every downstream reference (validation, env-file rendering)
    working against the single ``args.mqtt_password`` attribute without
    needing to know which of the two flags supplied it.
    """
    if args.mqtt_password and args.mqtt_password_stdin:
        raise InstallError("--mqtt-password and --mqtt-password-stdin are mutually exclusive.")
    if args.mqtt_password_stdin:
        args.mqtt_password = sys.stdin.readline().rstrip("\n")


def _validate_credential_args(args: argparse.Namespace) -> None:
    """The three credential values are all-or-nothing - a partial set is
    almost certainly a typo (a forgotten flag), not an intentional blank
    config, so it's rejected rather than silently falling back to blank."""
    provided = (args.mqtt_host, args.mqtt_username, args.mqtt_password)
    if any(provided) and not all(provided):
        raise InstallError(
            "--mqtt-host, --mqtt-username, and one of --mqtt-password / "
            "--mqtt-password-stdin must be given together, or not at all."
        )

    # agent.env is a flat KEY=VALUE file (see _render_env_file); a value
    # containing a newline would spill into the next line and corrupt it,
    # silently producing a broken or unintended config.
    for name, value in (
        ("--mqtt-host", args.mqtt_host),
        ("--mqtt-username", args.mqtt_username),
        ("--mqtt-password", args.mqtt_password),
        ("--mqtt-topic", args.mqtt_topic),
    ):
        if value and ("\n" in value or "\r" in value):
            raise InstallError(f"{name} may not contain a newline.")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging()

    try:
        _resolve_password(args)
        _validate_credential_args(args)
    except InstallError as exc:
        logger.error("Invalid arguments: %s", exc)
        return 1

    rollback = _RollbackStack()
    env_file_existed = ENV_FILE.exists()
    # Truthy, not "is not None": matches _validate_credential_args' and
    # _ensure_env_file's own checks, so an edge case like `--mqtt-host ''`
    # is treated identically (as "not supplied") everywhere, not just here.
    credentials_supplied = bool(args.mqtt_host)
    have_real_credentials = env_file_existed or credentials_supplied

    try:
        _check_prerequisites()
        _print_diagnostics()
        _ensure_service_account(rollback)
        _ensure_dialout_group_membership()
        _ensure_arduino_toolchain()
        _ensure_venv(rollback)
        _install_package_into_venv()
        _install_vehicle_software_into_venv()
        _write_supervisor(rollback)
        _ensure_config_dir(rollback)
        _ensure_env_file(rollback, args)
        _write_unit_file(rollback)
        _daemon_reload()
        _enable_service()
        _start_service(strict=have_real_credentials)

        if have_real_credentials:
            _verify_running()
        else:
            logger.warning(
                "Service did not start: %s was just created with blank "
                "credentials, so this is expected. Fill it in, then run: "
                "sudo systemctl restart %s",
                ENV_FILE,
                SERVICE_NAME,
            )
    except InstallError as exc:
        logger.error("Install failed: %s", exc)
        rollback.unwind()
        return 1

    _print_next_steps(credentials_supplied=have_real_credentials)
    return 0


def _check_prerequisites() -> None:
    if not system_checks.is_root():
        raise InstallError("must be run as root (try: sudo jetstan-agent-install)")
    if not system_checks.has_systemd():
        raise InstallError("systemd not detected on this system")


def _print_diagnostics() -> None:
    logger.info("OS: %s", system_checks.os_release_pretty_name())
    logger.info("Architecture: %s", system_checks.architecture())
    logger.info("Python: %s", sys.executable)
    logger.info("jetstan-agent version: %s", current_version())


def _user_exists(name: str) -> bool:
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def _group_exists(name: str) -> bool:
    try:
        grp.getgrnam(name)
        return True
    except KeyError:
        return False


def _nologin_shell() -> str:
    return shutil.which("nologin") or "/usr/sbin/nologin"


def _ensure_service_account(rollback: _RollbackStack) -> None:
    if _user_exists(SERVICE_USER):
        logger.info("System user '%s' already exists.", SERVICE_USER)
        return

    created_group = not _group_exists(SERVICE_GROUP)
    if created_group:
        _run(["groupadd", "--system", SERVICE_GROUP], "create group")

    _run(
        [
            "useradd",
            "--system",
            "--gid",
            SERVICE_GROUP,
            "--no-create-home",
            "--shell",
            _nologin_shell(),
            SERVICE_USER,
        ],
        "create user",
    )

    def _undo() -> None:
        _run(["userdel", SERVICE_USER], "remove user", check=False)
        if created_group:
            _run(["groupdel", SERVICE_GROUP], "remove group", check=False)

    rollback.push(f"remove system account '{SERVICE_USER}'", _undo)


def _ensure_dialout_group_membership() -> None:
    """Grant the service account access to USB-serial devices (Arduino, etc.).

    Best-effort and run unconditionally (not gated on ARDUINO_ENABLED,
    which lives in agent.env and can be toggled without a reinstall):
    on a system with no 'dialout' group this silently does nothing
    rather than failing the whole install over an optional feature.
    Idempotent, so re-running the installer on an existing account
    (which skips _ensure_service_account entirely) still self-heals.
    """
    if not _group_exists(DIALOUT_GROUP):
        return
    _run(["usermod", "-aG", DIALOUT_GROUP, SERVICE_USER], "add service account to dialout group")


def _ensure_arduino_toolchain() -> None:
    """Provision avrdude + arduino-cli, root-level, once - see
    arduino_provision.py's own docstring for exactly why this has to
    live here (root, install-time) rather than in the unprivileged
    runtime's own bootstrap_environment.

    Best-effort, matching _install_vehicle_software_into_venv and
    _ensure_dialout_group_membership just above: ARDUINO_ENABLED lives in
    agent.env and can be turned on later, after a restart, with no
    reinstall - a provisioning failure here (typically: no network at
    install time) must not brick the install of the always-needed
    OTA/MQTT agent itself. If Arduino support is ever enabled without
    this having succeeded, the runtime's own validate_environment (see
    software/deployment/bootstrap.py) is the real, hard gate - it fails
    loudly and blocks firmware/telemetry until this is retried.
    """
    try:
        arduino_provision.ensure_avrdude_installed()
    except arduino_provision.ProvisionError as exc:
        logger.warning(
            "Could not provision avrdude automatically (%s) - Arduino support won't "
            "work until this is resolved, either on a future reinstall or by running "
            "'sudo apt install avrdude' manually.",
            exc,
        )

    try:
        arduino_provision.ensure_arduino_cli_installed()
    except arduino_provision.ProvisionError as exc:
        logger.warning(
            "Could not provision arduino-cli automatically (%s) - Arduino support "
            "won't work until this is resolved; see the 'Arduino toolchain' section "
            "of INSTALL.md for a manual fallback.",
            exc,
        )


def _venv_python() -> Path:
    return VENV_DIR / "bin" / "python"


def _ensure_venv(rollback: _RollbackStack) -> None:
    if VENV_DIR.exists():
        logger.info("Venv already exists at %s.", VENV_DIR)
        return

    OPT_DIR.mkdir(parents=True, exist_ok=True)
    _run([sys.executable, "-m", "venv", str(VENV_DIR)], "create venv")
    _run(["chown", "-R", f"{SERVICE_USER}:{SERVICE_GROUP}", str(VENV_DIR)], "chown venv")
    rollback.push(
        f"remove venv at {VENV_DIR}",
        lambda: shutil.rmtree(VENV_DIR, ignore_errors=True),
    )


def _install_package_into_venv() -> None:
    target_version = current_version()
    spec = f"jetstan-agent=={target_version}" if target_version else "jetstan-agent"
    _run(
        [str(_venv_python()), "-m", "pip", "install", "--no-input", "--upgrade", spec],
        f"install {spec} into venv",
    )


# Not a jetstan_agent dependency (see pyproject.toml's own comment on why
# fastapi/numpy/onnxruntime belong to jetstan_ev_software, not this
# package) - installed here, as a separate step, purely so it lands in
# the same venv. message_router.py's _load_custom_handlers() imports
# `software.handlers` in-process at startup; without this package present
# there, every application-specific MQTT command (including
# `software.available`) silently falls through to "Unknown command type"
# regardless of which jetstan-agent version is running - that message
# does not mean jetstan-agent is stale, it means this package is absent.
_VEHICLE_SOFTWARE_PACKAGE_NAME = "jetstan_ev_software"


def _install_vehicle_software_into_venv() -> None:
    """Best-effort: a missing or not-yet-published vehicle-software
    release must not block jetstan-agent itself from installing and
    running - same "optional feature, don't fail the whole install over
    it" reasoning as _ensure_dialout_group_membership. Installed
    unpinned (whatever's latest): OTA updates afterward pin an exact
    version via the `software.available` MQTT message
    (software/handlers.py's own updater), so there is no meaningful
    "current version" for a bootstrap install to target.
    """
    result = _run(
        [
            str(_venv_python()),
            "-m",
            "pip",
            "install",
            "--no-input",
            "--upgrade",
            _VEHICLE_SOFTWARE_PACKAGE_NAME,
        ],
        f"install {_VEHICLE_SOFTWARE_PACKAGE_NAME} into venv",
        check=False,
    )
    if result.returncode != 0:
        logger.warning(
            "Could not install %s (%s) - vehicle-software OTA updates won't be "
            "routed until this succeeds, either on a future reinstall or by "
            "running it manually: %s -m pip install %s",
            _VEHICLE_SOFTWARE_PACKAGE_NAME,
            result.stderr.strip(),
            _venv_python(),
            _VEHICLE_SOFTWARE_PACKAGE_NAME,
        )


def _write_supervisor(rollback: _RollbackStack) -> None:
    """Copy the packaged supervisor script out to a location the venv's
    own upgrades never touch (see SUPERVISOR_PATH's comment).

    Always rewritten (like the unit file, unlike agent.env): this is
    infrastructure this project owns, not user configuration, so a
    reinstall should always sync it to whatever this installed version
    ships - an old copy left behind after an installer bugfix would
    defeat the point of shipping the fix at all.
    """
    supervisor_existed = SUPERVISOR_PATH.exists()
    content = files("jetstan_agent.templates").joinpath("supervisor.py").read_text()
    atomic_write(SUPERVISOR_PATH, content)
    os.chmod(SUPERVISOR_PATH, 0o755)

    if not supervisor_existed:
        rollback.push(f"remove {SUPERVISOR_PATH}", lambda: SUPERVISOR_PATH.unlink(missing_ok=True))


def _ensure_config_dir(rollback: _RollbackStack) -> None:
    if ETC_DIR.exists():
        return

    ETC_DIR.mkdir(parents=True)
    os.chmod(ETC_DIR, 0o750)
    shutil.chown(ETC_DIR, user="root", group=SERVICE_GROUP)
    rollback.push(f"remove {ETC_DIR}", lambda: shutil.rmtree(ETC_DIR, ignore_errors=True))


def _ensure_env_file(rollback: _RollbackStack, args: argparse.Namespace) -> None:
    if ENV_FILE.exists():
        logger.info("Config already exists at %s (not overwritten).", ENV_FILE)
        return

    if args.mqtt_host:
        logger.info("Writing %s with the supplied MQTT credentials.", ENV_FILE)
        content = _render_env_file(args)
    else:
        content = files("jetstan_agent.templates").joinpath("agent.env.example").read_text()

    atomic_write(ENV_FILE, content)
    os.chmod(ENV_FILE, 0o600)
    shutil.chown(ENV_FILE, user=SERVICE_USER, group=SERVICE_GROUP)
    rollback.push(f"remove {ENV_FILE}", lambda: ENV_FILE.unlink(missing_ok=True))


def _render_env_file(args: argparse.Namespace) -> str:
    return (
        f"MQTT_HOST={args.mqtt_host}\n"
        f"MQTT_PORT={args.mqtt_port}\n"
        f"MQTT_USERNAME={args.mqtt_username}\n"
        f"MQTT_PASSWORD={args.mqtt_password}\n"
        f"MQTT_TOPIC={args.mqtt_topic}\n"
    )


def _write_unit_file(rollback: _RollbackStack) -> None:
    config = ServiceUnitConfig(
        exec_start=f"{_venv_python()} {SUPERVISOR_PATH}",
        user=SERVICE_USER,
        group=SERVICE_GROUP,
        environment_file=str(ENV_FILE),
        venv_dir=str(VENV_DIR),
    )
    unit_existed = UNIT_PATH.exists()
    atomic_write(UNIT_PATH, render_unit_file(config))

    if not unit_existed:
        rollback.push(f"remove {UNIT_PATH}", lambda: UNIT_PATH.unlink(missing_ok=True))


def _daemon_reload() -> None:
    _run(["systemctl", "daemon-reload"], "reload systemd")


def _enable_service() -> None:
    _run(["systemctl", "enable", SERVICE_NAME], "enable service")


def _start_service(strict: bool = True) -> None:
    _run(["systemctl", "restart", SERVICE_NAME], "start service", check=strict)


def _verify_running() -> None:
    deadline = time.monotonic() + START_VERIFY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["systemctl", "is-active", SERVICE_NAME],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if result.stdout.strip() == "active":
            logger.info("Service is active and running.")
            return
        time.sleep(START_VERIFY_POLL_SECONDS)

    journal = subprocess.run(
        ["journalctl", "-u", SERVICE_NAME, "-n", "50", "--no-pager"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    logger.error(
        "Service did not become active within %ds.\n%s",
        START_VERIFY_TIMEOUT_SECONDS,
        journal.stdout,
    )
    raise InstallError("service failed to start; see journal output above")


def _run(
    command: list[str], description: str, check: bool = True
) -> subprocess.CompletedProcess:
    logger.debug("Running: %s", " ".join(command))
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=_SUBPROCESS_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        raise InstallError(f"timed out trying to {description}") from exc

    if check and result.returncode != 0:
        raise InstallError(f"failed to {description}: {result.stderr.strip()}")
    return result


def _print_next_steps(credentials_supplied: bool) -> None:
    logger.info("=" * 60)
    if credentials_supplied:
        logger.info("jetstan-agent installed and running.")
        logger.info("Check: jetstan-agent status / jetstan-agent logs")
    else:
        logger.info("jetstan-agent installed.")
        logger.info("Next steps:")
        logger.info("  1. Edit %s with your HiveMQ credentials.", ENV_FILE)
        logger.info("  2. Run: sudo systemctl restart %s", SERVICE_NAME)
        logger.info("  3. Check: jetstan-agent status / jetstan-agent logs")
    logger.info("=" * 60)


if __name__ == "__main__":
    sys.exit(main())
