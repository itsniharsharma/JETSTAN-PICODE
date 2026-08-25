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
import tempfile
import time
import urllib.error
import urllib.request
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
DOCKER_GROUP = "docker"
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
# Default timeout for _run() calls that don't pass their own (e.g.
# _install_package_into_venv, _install_vehicle_software_into_venv,
# _ensure_venv). 900s (15 min), not 180s: confirmed on real Raspberry Pi
# provisioning (Debian 13/aarch64) that `pip install jetstan-agent==<version>`
# can legitimately take longer than 180s even with working PyPI/piwheels
# connectivity - a slow/ARM-built wheel resolution and download over a
# vehicle-grade network connection, not a hang. Explicit shorter timeouts
# elsewhere in this file (e.g. _DOCKER_INSTALL_TIMEOUT_SECONDS) are
# deliberately unaffected by this default.
_SUBPROCESS_TIMEOUT_SECONDS = 900
_DOCKER_INSTALL_SCRIPT_URL = "https://get.docker.com"
_DOCKER_INSTALL_TIMEOUT_SECONDS = 300
_DOCKER_INSTALL_SCRIPT_DOWNLOAD_TIMEOUT_SECONDS = 30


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
    parser.add_argument(
        "--docker-image",
        help="GHCR image repository for vehicle-software Docker OTA, "
        "e.g. ghcr.io/<owner>/jetstan-edge (no tag/digest).",
    )
    parser.add_argument("--ghcr-username", help="GHCR username, for `docker login`.")
    parser.add_argument(
        "--ghcr-token",
        help="GHCR pull token (read:packages scope only). Visible in shell history and "
        "'ps' output while this command runs - prefer --ghcr-token-stdin.",
    )
    parser.add_argument(
        "--ghcr-token-stdin",
        action="store_true",
        help="Read the GHCR token from stdin instead of --ghcr-token "
        "(avoids shell history / process-list exposure).",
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


def _resolve_ghcr_token(args: argparse.Namespace) -> None:
    """Mirrors _resolve_password: same stdin-vs-flag resolution, same
    reasoning (a token typed as a bare flag value lands in shell history
    and 'ps' output; stdin does not)."""
    if args.ghcr_token and args.ghcr_token_stdin:
        raise InstallError("--ghcr-token and --ghcr-token-stdin are mutually exclusive.")
    if args.ghcr_token_stdin:
        args.ghcr_token = sys.stdin.readline().rstrip("\n")


def _validate_docker_args(args: argparse.Namespace) -> None:
    """Mirrors _validate_credential_args: all-or-nothing (a partial set
    is almost certainly a forgotten flag, not an intentional blank
    config), and no value may contain a newline (agent.env is a flat
    KEY=VALUE file - see _ensure_docker_config)."""
    provided = (args.docker_image, args.ghcr_username, args.ghcr_token)
    if any(provided) and not all(provided):
        raise InstallError(
            "--docker-image, --ghcr-username, and one of --ghcr-token / "
            "--ghcr-token-stdin must be given together, or not at all."
        )

    for name, value in (
        ("--docker-image", args.docker_image),
        ("--ghcr-username", args.ghcr_username),
        ("--ghcr-token", args.ghcr_token),
    ):
        if value and ("\n" in value or "\r" in value):
            raise InstallError(f"{name} may not contain a newline.")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging()

    try:
        _resolve_password(args)
        _validate_credential_args(args)
        _resolve_ghcr_token(args)
        _validate_docker_args(args)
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
        _ensure_docker_installed()
        _ensure_docker_running()
        _ensure_docker_group_membership()
        _verify_docker_usable()
        _ensure_venv(rollback)
        _install_package_into_venv()
        _install_vehicle_software_into_venv()
        _ensure_venv_ownership()
        _write_supervisor(rollback)
        _ensure_config_dir(rollback)
        _ensure_env_file(rollback, args)
        _ensure_docker_config(rollback, args)
        _write_unit_file(rollback)
        _daemon_reload()
        _enable_service(rollback)
        _start_service(rollback, strict=have_real_credentials)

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


def _docker_installed() -> bool:
    return shutil.which("docker") is not None


def _ensure_docker_installed() -> None:
    """Install Docker Engine, once, at provisioning time - never as part
    of an OTA push (same "install-time only, never over MQTT" reasoning
    as arduino_provision.py's own toolchain provisioning, applied here
    to a second piece of host tooling docker_updater.py depends on).

    Idempotent (requirement 2/3): a no-op if `docker` is already on
    PATH, whether jetstan-agent installed it on a prior run or it was
    already present as shared host infrastructure - never reinstalled.

    Unlike the Arduino toolchain and vehicle-software install (both
    best-effort, since ARDUINO_ENABLED/software OTA are optional
    features), a Docker install failure here fails the whole
    installer run: Phase 2C's own goal is "Pi is ready for Docker OTA"
    as a real provisioning outcome, not an optional extra - see
    _verify_docker_usable, the actual gate before "provisioning
    successful" is declared.

    Never rolled back on a later install-step failure, and never
    removed by the uninstaller (see uninstaller.py) - Docker is host
    infrastructure this project doesn't own the lifecycle of, the same
    reasoning that already keeps a failed install from tearing down an
    existing system account's *group* memberships, just applied to a
    whole separate piece of software here.
    """
    if _docker_installed():
        logger.info("Docker is already installed; skipping installation.")
        return

    logger.info("Docker not found; installing via Docker's official convenience script...")
    with tempfile.TemporaryDirectory(prefix="jetstan-docker-install-") as tmp_dir:
        script_path = Path(tmp_dir) / "get-docker.sh"
        try:
            with urllib.request.urlopen(
                _DOCKER_INSTALL_SCRIPT_URL, timeout=_DOCKER_INSTALL_SCRIPT_DOWNLOAD_TIMEOUT_SECONDS
            ) as response:
                script_path.write_bytes(response.read())
        except (urllib.error.URLError, OSError) as exc:
            raise InstallError(f"failed to download the Docker install script: {exc}") from exc

        _run(
            ["sh", str(script_path)],
            "install Docker Engine",
            timeout=_DOCKER_INSTALL_TIMEOUT_SECONDS,
        )

    if not _docker_installed():
        raise InstallError(
            "Docker installation script completed but the `docker` command is still not "
            "on PATH."
        )
    logger.info("Docker installed successfully.")


def _ensure_docker_running() -> None:
    """Idempotent - `systemctl enable --now` is a no-op on an
    already-enabled-and-running unit, whether Docker was just installed
    above or was already present and already running."""
    _run(["systemctl", "enable", "--now", "docker"], "enable and start the Docker daemon")


def _ensure_docker_group_membership() -> None:
    """Grant the service account access to /var/run/docker.sock without
    needing unattended root/sudo for every `docker` CLI call from
    docker_updater.py (requirement 9) - same pattern as
    _ensure_dialout_group_membership for serial access, and (like that
    function) idempotent: `usermod -aG` on an account already in the
    group is a safe no-op, so this runs unconditionally on every
    install, not just a fresh one.

    Worth being honest about, not just implementing: membership in the
    'docker' group is root-equivalent access to the host (anyone who
    can reach the Docker socket can trivially run a privileged,
    host-mounting container). There is no narrower standard mechanism
    for unattended Docker CLI access than this - the same tradeoff any
    automated process using the Docker CLI/API makes. This does not
    change the `jetstan` account's real containment as much as its
    other restrictions (NoNewPrivileges, empty CapabilityBoundingSet,
    ProtectSystem=strict) might suggest in isolation; a compromise of
    the agent process must be treated as a compromise of the whole
    host once Docker support is configured.
    """
    if not _group_exists(DOCKER_GROUP):
        logger.warning(
            "'%s' group not found after Docker installation; skipping group membership - "
            "this should not happen on a normal Docker install.",
            DOCKER_GROUP,
        )
        return
    _run(["usermod", "-aG", DOCKER_GROUP, SERVICE_USER], "add service account to docker group")


def _verify_docker_usable() -> None:
    """The actual gate before provisioning is declared successful
    (requirement 13) - covers both "Docker is present" and "the daemon
    is actually reachable", which _docker_installed() alone (a PATH
    check) cannot prove."""
    version_result = _run(["docker", "--version"], "check docker --version")
    logger.info("Docker version: %s", version_result.stdout.strip())

    info_result = _run(
        ["docker", "info"], "check `docker info` (confirms the daemon is reachable)"
    )
    logger.debug("docker info: %s", info_result.stdout.strip())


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


def _ensure_venv_ownership() -> None:
    """Re-chown the whole venv tree to the service account, after every
    package install into it - not just once, right after `python -m
    venv` creates the directory (see _ensure_venv, which chowns before
    any package is installed).

    Root cause of a real Raspberry Pi provisioning failure this fixes:
    the installer runs as root throughout (see _check_prerequisites),
    so _install_package_into_venv/_install_vehicle_software_into_venv
    write jetstan_agent's (and jetstan_ev_software's) actual files into
    the venv as root, regardless of the venv directory's own ownership
    at the time those pip commands run - root can always write there
    either way, so pip itself never fails, and this step's own absence
    was invisible from the installer's own output. The systemd service
    then runs as the unprivileged `jetstan` account (see the unit's
    User=), and depending on the root shell's umask, root-owned files
    pip just created may not be readable by a different user at all -
    "ModuleNotFoundError: No module named 'jetstan_agent'" despite the
    package being genuinely present on disk, confirmed as the actual
    cause of exactly that failure in production. Idempotent and cheap
    (a `chown -R`) - run unconditionally after every install, fresh or
    re-run, not gated on whether the venv was just created, since a
    re-run's own `pip install --upgrade` (also run as root) can just as
    easily reintroduce the same problem in an already-existing venv.
    """
    _run(
        ["chown", "-R", f"{SERVICE_USER}:{SERVICE_GROUP}", str(VENV_DIR)],
        "re-chown venv after package installation",
    )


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


_DOCKER_ENV_KEYS = ("DOCKER_IMAGE", "GHCR_USERNAME", "GHCR_TOKEN")


def _parse_env_values(content: str) -> dict[str, str]:
    """Parse a flat KEY=VALUE agent.env file into a dict, ignoring blank
    lines and comments. Used only for the idempotency check below - a
    real config-file parser this is not, and doesn't need to be (see
    _render_env_file, which is the only place this format is ever
    written from scratch).
    """
    values: dict[str, str] = {}
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


def _ensure_docker_config(rollback: _RollbackStack, args: argparse.Namespace) -> None:
    """Add DOCKER_IMAGE/GHCR_USERNAME/GHCR_TOKEN to the existing
    agent.env - unlike _ensure_env_file (which only ever writes the
    file once, from a blank slate), this step is designed to run
    against an agent.env that may already exist from a prior,
    pre-Docker install: Docker support was added to Jetstan after MQTT
    provisioning already existed as this project's own established
    pattern, so re-running the installer on an existing device must be
    able to *add* Docker/GHCR configuration without touching anything
    already there (ARDUINO_* overrides, an already-working MQTT config,
    etc.) - a full-file rewrite would risk exactly that.

    Idempotent (requirement 14): if all three keys are already present,
    this does nothing at all, regardless of what
    --docker-image/--ghcr-* flags are passed this run - re-running the
    installer must never duplicate lines or silently clobber a working
    GHCR credential with a stale or different one supplied by mistake
    on a later invocation. To intentionally change GHCR credentials,
    edit agent.env directly and restart the service - the same existing
    story MQTT credential rotation already has (see _ensure_env_file).
    """
    if not ENV_FILE.exists():
        # _ensure_env_file (called immediately before this) always
        # creates it - unreachable in practice, but never assume
        # ordering elsewhere in this module can't change.
        return

    existing_content = ENV_FILE.read_text()
    existing_values = _parse_env_values(existing_content)
    # A real, non-empty value - a blank `DOCKER_IMAGE=` line (e.g. from
    # the commented-out documentation in agent.env.example, or a value
    # a human cleared by hand) must never be mistaken for "already
    # configured" (see this function's own docstring and
    # agent.env.example's own comment on exactly this).
    already_configured = all(existing_values.get(key) for key in _DOCKER_ENV_KEYS)
    if already_configured:
        logger.info("Docker/GHCR configuration already present in %s (not overwritten).", ENV_FILE)
        return

    if not args.docker_image:
        logger.warning(
            "Docker/GHCR configuration not supplied - Docker OTA deployments won't work "
            "until %s is manually updated with DOCKER_IMAGE/GHCR_USERNAME/GHCR_TOKEN and "
            "the service is restarted (sudo systemctl restart %s).",
            ENV_FILE,
            SERVICE_NAME,
        )
        return

    logger.info("Adding Docker/GHCR configuration to %s.", ENV_FILE)
    addition = (
        "\n# Docker/GHCR vehicle-software deployment (see docker_updater.py)\n"
        f"DOCKER_IMAGE={args.docker_image}\n"
        f"GHCR_USERNAME={args.ghcr_username}\n"
        f"GHCR_TOKEN={args.ghcr_token}\n"
    )
    new_content = existing_content.rstrip("\n") + "\n" + addition.lstrip("\n")
    atomic_write(ENV_FILE, new_content)
    os.chmod(ENV_FILE, 0o600)
    shutil.chown(ENV_FILE, user=SERVICE_USER, group=SERVICE_GROUP)

    def _undo() -> None:
        atomic_write(ENV_FILE, existing_content)

    rollback.push(f"restore {ENV_FILE} to its pre-Docker-config content", _undo)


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
        def _undo() -> None:
            UNIT_PATH.unlink(missing_ok=True)
            # Confirmed on real hardware as the actual root cause of a
            # production incident: without this second reload, systemd
            # keeps the now-deleted unit "loaded" in memory - `systemctl
            # cat` reports "unit changed on disk" and then "No such file
            # or directory", while `systemctl show` still returns the
            # stale FragmentPath/ExecStart/EnvironmentFiles referencing
            # files rollback has already removed. daemon-reload is what
            # actually makes systemd notice the file is gone and forget
            # the unit, rather than leaving it orphaned (and, with
            # Restart=always still in effect from before rollback ran,
            # potentially still trying to restart it against files that
            # no longer exist).
            _run(
                ["systemctl", "daemon-reload"],
                "reload systemd after removing unit",
                check=False,
            )

        rollback.push(f"remove {UNIT_PATH} and reload systemd", _undo)


def _daemon_reload() -> None:
    _run(["systemctl", "daemon-reload"], "reload systemd")


def _service_is_enabled() -> bool:
    """Read-only check (mirrors _docker_installed()'s own shape) - used
    to decide whether _enable_service()'s own rollback should disable
    the unit at all. Only ever disables a unit THIS transaction is what
    enabled; a pre-existing, already-enabled service (a re-run/upgrade
    of a working install) must survive a failed re-provisioning attempt
    exactly as it was found - the same "only undo what this run
    created" convention _ensure_env_file/_write_unit_file/
    _write_supervisor already follow for files.
    """
    result = subprocess.run(
        ["systemctl", "is-enabled", SERVICE_NAME],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return result.stdout.strip() == "enabled"


def _enable_service(rollback: _RollbackStack) -> None:
    already_enabled = _service_is_enabled()
    _run(["systemctl", "enable", SERVICE_NAME], "enable service")
    if not already_enabled:
        rollback.push(
            f"disable {SERVICE_NAME} (newly enabled this run)",
            lambda: _run(["systemctl", "disable", SERVICE_NAME], "disable service", check=False),
        )


def _start_service(rollback: _RollbackStack, strict: bool = True) -> None:
    """Deliberately does NOT delegate to _run()'s own check=True path.

    `systemctl restart` on a Type=notify unit blocks until the unit
    either signals readiness or its start job fails, and reports a
    failure by returning non-zero IMMEDIATELY - this is the common
    case for a unit whose main process crashes at startup (a Python
    import error, a missing file, a bad ExecStart=), not just a
    slow/never-ready service. If this delegated to _run(check=strict),
    _run() would raise InstallError right here, which would propagate
    straight to main()'s `except InstallError: rollback.unwind()`
    WITHOUT ever reaching _verify_running() below - meaning
    _log_service_failure_diagnostics() (called from inside
    _verify_running()) would never run at all, and rollback would
    delete the venv/unit/config before anyone could inspect why the
    service actually failed.

    Confirmed as a real production incident, not a hypothetical: a
    Raspberry Pi provisioning run failed with systemctl's own generic
    "Job for jetstan-agent.service failed because the control process
    exited with error code" message and nothing else - exactly this
    code path, exactly this exception shape, with zero `systemctl
    status`/`journalctl` output ever captured, because the previous
    diagnostics-before-rollback fix only lived inside _verify_running()
    (which handles the OTHER failure mode: a service that starts but
    never reaches "active" in time), never here.

    A second production incident, found after that fix: rollback had
    no idea a start had even been attempted. `daemon-reload` and
    `enable` (both called just before this function, in main()) never
    pushed anything onto the rollback stack either, so a failure here
    (or in _verify_running() below) unwound straight to deleting
    files - venv, supervisor, agent.env, the unit itself - while
    systemd still had the unit loaded, freshly (re)started, and (with
    Restart=always in effect) potentially still retrying against files
    that no longer existed. Confirmed on real hardware: after such a
    rollback, `systemctl cat jetstan-agent.service` reported "unit
    changed on disk" followed by "No such file or directory" - proof
    systemd's own view of the unit had gone stale relative to what
    rollback had already deleted.

    The rollback push below runs BEFORE the restart attempt, not
    after: if the install is rolled back for ANY reason from this
    point on (this start failing, or a later step failing), nothing
    must be left running/auto-restarting against files rollback is
    about to remove. `systemctl stop` on an already-stopped/failed
    unit is a safe no-op.
    """
    rollback.push(
        f"stop {SERVICE_NAME} (this run attempted to (re)start it)",
        lambda: _run(["systemctl", "stop", SERVICE_NAME], "stop service", check=False),
    )
    result = _run(["systemctl", "restart", SERVICE_NAME], "start service", check=False)
    if strict and result.returncode != 0:
        _log_service_failure_diagnostics()
        raise InstallError(f"failed to start service: {result.stderr.strip()}")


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

    _log_service_failure_diagnostics()
    raise InstallError("service failed to start; see diagnostics above")


def _log_service_failure_diagnostics() -> None:
    """Capture exactly what an operator would run by hand to debug a
    failed service start - `systemctl status` and recent `journalctl`
    output - and log both BEFORE main()'s own `except InstallError:
    rollback.unwind()` runs and deletes the evidence (removes the venv,
    the unit file, etc.).

    Called from BOTH service-startup failure modes, deliberately:
    _start_service() (the unit's start job itself fails - e.g. the main
    process crashes immediately) and _verify_running() (the unit starts
    but never reaches "active" within the poll window). These are
    different failures with different causes; both must be diagnosed
    before rollback, and there must be exactly one place that knows how
    to capture that diagnosis, not one copy per call site that's easy
    to add a third of and forget.

    ``check=False`` throughout: a non-active/failed unit makes
    `systemctl status` itself exit non-zero by systemd's own
    convention - that must never be mistaken for this diagnostic
    capture having failed.
    """
    status = subprocess.run(
        ["systemctl", "status", SERVICE_NAME, "--no-pager"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    logger.error("systemctl status %s:\n%s", SERVICE_NAME, status.stdout)

    journal = subprocess.run(
        ["journalctl", "-u", SERVICE_NAME, "-n", "50", "--no-pager"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    logger.error(
        "Service did not become active within %ds. journalctl -u %s (last 50 lines):\n%s",
        START_VERIFY_TIMEOUT_SECONDS,
        SERVICE_NAME,
        journal.stdout,
    )


def _run(
    command: list[str],
    description: str,
    check: bool = True,
    timeout: int = _SUBPROCESS_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    logger.debug("Running: %s", " ".join(command))
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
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
