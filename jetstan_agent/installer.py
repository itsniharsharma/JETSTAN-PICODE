"""Installer entry point: turns `pip install jetstan-agent` into a managed
systemd service.

Every step checks existing state before acting, so running the installer
twice is always safe. If a later step fails, everything this run actually
created is unwound in reverse order (LIFO) via the rollback stack.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
from importlib.resources import files
from pathlib import Path
from typing import Callable

from jetstan_agent import system_checks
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


def main() -> int:
    configure_logging()
    rollback = _RollbackStack()
    env_file_existed = ENV_FILE.exists()

    try:
        _check_prerequisites()
        _print_diagnostics()
        _ensure_service_account(rollback)
        _ensure_dialout_group_membership()
        _ensure_venv(rollback)
        _install_package_into_venv()
        _ensure_config_dir(rollback)
        _ensure_env_file(rollback)
        _write_unit_file(rollback)
        _daemon_reload()
        _enable_service()
        _start_service(strict=env_file_existed)

        if env_file_existed:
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

    _print_next_steps()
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


def _ensure_config_dir(rollback: _RollbackStack) -> None:
    if ETC_DIR.exists():
        return

    ETC_DIR.mkdir(parents=True)
    os.chmod(ETC_DIR, 0o750)
    shutil.chown(ETC_DIR, user="root", group=SERVICE_GROUP)
    rollback.push(f"remove {ETC_DIR}", lambda: shutil.rmtree(ETC_DIR, ignore_errors=True))


def _ensure_env_file(rollback: _RollbackStack) -> None:
    if ENV_FILE.exists():
        logger.info("Config already exists at %s (not overwritten).", ENV_FILE)
        return

    template = files("jetstan_agent.templates").joinpath("agent.env.example").read_text()
    _atomic_write(ENV_FILE, template)
    os.chmod(ENV_FILE, 0o600)
    shutil.chown(ENV_FILE, user=SERVICE_USER, group=SERVICE_GROUP)
    rollback.push(f"remove {ENV_FILE}", lambda: ENV_FILE.unlink(missing_ok=True))


def _write_unit_file(rollback: _RollbackStack) -> None:
    config = ServiceUnitConfig(
        exec_start=f"{_venv_python()} -m jetstan_agent run",
        user=SERVICE_USER,
        group=SERVICE_GROUP,
        environment_file=str(ENV_FILE),
        venv_dir=str(VENV_DIR),
    )
    unit_existed = UNIT_PATH.exists()
    _atomic_write(UNIT_PATH, render_unit_file(config))

    if not unit_existed:
        rollback.push(f"remove {UNIT_PATH}", lambda: UNIT_PATH.unlink(missing_ok=True))


def _atomic_write(path: Path, content: str) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content)
    os.replace(tmp_path, path)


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


def _print_next_steps() -> None:
    logger.info("=" * 60)
    logger.info("jetstan-agent installed.")
    logger.info("Next steps:")
    logger.info("  1. Edit %s with your HiveMQ credentials.", ENV_FILE)
    logger.info("  2. Run: sudo systemctl restart %s", SERVICE_NAME)
    logger.info("  3. Check: jetstan-agent status / jetstan-agent logs")
    logger.info("=" * 60)


if __name__ == "__main__":
    sys.exit(main())
