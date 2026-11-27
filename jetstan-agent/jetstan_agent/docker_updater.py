"""Docker-based OTA updater for the vehicle-software container.

Phase 2B's second, independent deployment path alongside the existing
pip-based one (``updater.py`` / ``software.available``, unmodified).
Triggered by ``message_router.py``'s ``_handle_software_docker_available``
for a ``{"type": "software.docker_available", "version": ..., "image":
..., "digest": ...}`` MQTT message - see that module for the thin
dispatch layer; everything below is the actual Docker Engine interaction,
deliberately kept out of the MQTT client, message router, and config
parser (see this project's own architecture conventions - the same
separation ``updater.py`` already keeps from ``mqtt.py``).

Unlike the pip-based paths, this module never restarts jetstan-agent's
own process: the vehicle software runs in a separate container, entirely
outside this agent (see ``INSTALL.md``/``TECHNICAL.md``'s own
architecture diagrams - "the Agent remains outside the application
container").

---- Security: why every pull is by digest, never by tag ----

A Docker tag (``:0.1.12``) is mutable - the same tag can point at
different content over time, at the registry's/publisher's discretion.
An MQTT message's ``image``/``version``/``digest`` fields are
attacker-reachable data (this project's own threat model already
treats MQTT credential compromise as in scope - see TECHNICAL.md Sec
6.2) and are never trusted blindly:

1. ``image`` must exactly match this device's own configured
   ``DockerConfig.image`` (``DOCKER_IMAGE`` env var) - the registry and
   repository a device pulls from is a server-side, per-device
   configuration decision, never something a deployment message gets
   to choose (see ``_validate_message``).
2. Every pull targets ``<image>@<digest>``, never ``<image>:<version>``
   - content-addressed, not tag-addressed. This is the actual security
   mechanism, not a check performed after the fact: a digest reference
   cannot resolve to anything other than the exact content it names.
3. ``_verify_pulled_digest`` is real defense-in-depth on top of that
   (confirming the locally pulled image's own ``RepoDigests`` contains
   the expected digest), not the primary mechanism.

---- State ----

Persisted to ``/var/lib/jetstan/docker_deployment_state.json`` via the
same ``_atomic_write.atomic_write`` helper ``updater.py``'s own
self-update marker uses - the existing Agent persistent-state
mechanism, not a second, unrelated state store. A *separate file* from
``updater.py``'s ``update_state.json``, deliberately: that file is
scoped specifically to jetstan-agent's own package rollback (read by
the standalone, never-upgraded ``supervisor.py``); this one is an
unrelated concern (vehicle-software *container* state), and conflating
the two schemas into one file would make both harder to reason about
for no benefit. ``schema_version`` is included from the start so a
future format change has an explicit, backward-compatible migration
point (see ``_read_state``) rather than a silent reinterpretation of
old data.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from jetstan_agent._atomic_write import atomic_write
from jetstan_agent.config import ConfigError, DockerConfig

logger = logging.getLogger(__name__)

# ---- Deterministic container naming (never random - see module docstring) ----
_CONTAINER_NAME = "jetstan-edge"
_PREVIOUS_CONTAINER_NAME = "jetstan-edge-previous"
_FAILED_CONTAINER_NAME = "jetstan-edge-failed"

# ---- Health check: reuses software's own existing endpoint (see
# software/soc/api.py's own comment: "for health checks and the
# dashboard's Model status indicator") - never an invented protocol.
# Port matches the Dockerfile's own EXPOSE 8000 / CMD binding, fixed
# rather than configurable: the port is baked into the image itself, so
# making it independently configurable here would just create a
# mismatch risk, not real flexibility. ----
_HEALTH_CHECK_PORT = 8000
_HEALTH_CHECK_PATH = "/soc/status"
_HEALTH_CHECK_TIMEOUT_SECONDS = 60.0
_HEALTH_CHECK_POLL_INTERVAL_SECONDS = 2.0

_STATE_DIR = Path("/var/lib/jetstan")
_STATE_PATH = _STATE_DIR / "docker_deployment_state.json"
_STATE_SCHEMA_VERSION = 1

_LOGIN_TIMEOUT_SECONDS = 15
_PULL_TIMEOUT_SECONDS = 300  # matches updater.py's own _PIP_TIMEOUT_SECONDS convention
_INSPECT_TIMEOUT_SECONDS = 15
_RUN_TIMEOUT_SECONDS = 30
# rename/rm/start/inspect. Generous on purpose: on a Raspberry Pi that has
# just extracted a large image, the SD card is saturated and the Docker
# daemon can take tens of seconds to answer anything touching a container
# (observed: a `docker stop` taking ~47s, with every concurrent
# `docker inspect` on that container blocked behind it).
_LIFECYCLE_TIMEOUT_SECONDS = 60
# `docker stop -t <grace>`: SIGTERM, then SIGKILL after <grace> seconds.
# The CLI timeout must comfortably exceed the grace period, or the CLI is
# killed while the daemon is still mid-stop and every later step races it.
_STOP_GRACE_SECONDS = 20
_STOP_TIMEOUT_SECONDS = _STOP_GRACE_SECONDS + 60

_DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
# Deliberately close to Docker's own tag-name grammar - just enough to
# reject an absurd/injection-shaped value outright; this is a data
# sanity check, not a substitute for the digest-based pull itself being
# the real security boundary (see module docstring).
_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class InvalidDeploymentMessageError(RuntimeError):
    """The MQTT message's image/version/digest failed validation - never
    reaches Docker Engine."""


class DockerCommandError(RuntimeError):
    """A ``docker`` CLI invocation failed."""


class DigestMismatchError(RuntimeError):
    """The pulled image's own digest does not match what was requested."""


class GHCRAuthenticationError(RuntimeError):
    """``docker login`` was rejected. Never includes the token's value -
    only the registry and username (see ``_docker_credentials``)."""


# ---------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------


def _validate_message(
    image: str | None, version: str | None, digest: str | None
) -> tuple[str, str, str, DockerConfig]:
    if not image or not version or not digest:
        raise InvalidDeploymentMessageError("image, version, and digest are all required.")

    try:
        config = DockerConfig.from_env()
    except ConfigError as exc:
        raise InvalidDeploymentMessageError(
            f"Docker deployment is not configured on this device: {exc}"
        ) from exc

    expected_image = f"{config.image}:{version}"
    if image != expected_image:
        raise InvalidDeploymentMessageError(
            f"image '{image}' does not match this device's configured repository "
            f"'{config.image}' - refusing to pull an unexpected registry/repository."
        )
    if not _VERSION_PATTERN.match(version):
        raise InvalidDeploymentMessageError(f"version '{version}' is not a valid tag format.")
    if not _DIGEST_PATTERN.match(digest):
        raise InvalidDeploymentMessageError(f"digest '{digest}' is not a valid sha256 digest.")

    return image, version, digest, config


# ---------------------------------------------------------------------
# Docker CLI wrapper - every call goes through here, list-argv only,
# never shell=True (same convention as every other subprocess call in
# this repo - pip installs, arduino-cli, avrdude).
# ---------------------------------------------------------------------


def _docker(
    *args: str,
    env: dict[str, str] | None = None,
    input: str | None = None,  # noqa: A002 - matches subprocess.run's own kwarg name
    timeout: float = _LIFECYCLE_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    argv = ["docker", *args]
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False, env=env, input=input
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            args=argv, returncode=127, stdout="", stderr="docker executable not found on PATH"
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=argv, returncode=124, stdout="", stderr=f"docker command timed out after {timeout}s"
        )


def _docker_available() -> bool:
    return _docker("version", "--format", "{{.Server.Version}}", timeout=5).returncode == 0


@contextmanager
def _docker_credentials(config: DockerConfig) -> Iterator[dict[str, str]]:
    """Log in to the registry for the duration of this context only.

    ``DOCKER_CONFIG`` is pointed at a fresh, per-call temporary
    directory (removed automatically on exit) rather than the default
    ``$HOME/.docker/config.json`` - this device's `jetstan` account has
    no writable, persistent home directory (see installer.py's
    ``useradd --no-create-home`` and the systemd unit's
    ``ProtectHome=yes``), and more importantly, this means the
    credential file never persists on disk between deployments at all,
    reducing exposure to the smallest possible window. The token is
    passed via stdin (``--password-stdin``), never a CLI argument -
    process argv is visible to any other process on the same host
    (``ps aux`` and friends), which a plain ``-p <token>`` flag would
    expose; stdin is not.
    """
    with tempfile.TemporaryDirectory(prefix="jetstan-docker-config-") as tmp_dir:
        env = {**os.environ, "DOCKER_CONFIG": tmp_dir}
        result = _docker(
            "login",
            config.registry,
            "-u",
            config.ghcr_username,
            "--password-stdin",
            env=env,
            input=config.ghcr_token,
            timeout=_LOGIN_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            # Deliberately NOT including result.stderr here: this is the
            # one command that saw the token (via stdin) - even though
            # docker login doesn't echo the password back, this
            # exception message is kept token-free by construction, not
            # by trusting docker's own output not to leak it.
            raise GHCRAuthenticationError(
                f"docker login to {config.registry} as {config.ghcr_username} was rejected."
            )
        yield env


# ---------------------------------------------------------------------
# Pull + digest verification
# ---------------------------------------------------------------------


def _pull(digest_ref: str, env: dict[str, str]) -> None:
    result = _docker("pull", digest_ref, env=env, timeout=_PULL_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise DockerCommandError(f"docker pull {digest_ref} failed: {result.stderr.strip()}")


def _verify_pulled_digest(digest_ref: str, expected_digest: str) -> None:
    """Defense-in-depth on top of the digest-addressed pull itself (see
    module docstring): confirm the image now sitting in the local
    cache actually carries the expected digest among its own
    RepoDigests, rather than trusting the pull's exit code alone."""
    result = _docker(
        "image", "inspect", digest_ref, "--format", "{{json .RepoDigests}}", timeout=_INSPECT_TIMEOUT_SECONDS
    )
    if result.returncode != 0:
        raise DigestMismatchError(f"could not inspect pulled image {digest_ref}: {result.stderr.strip()}")

    try:
        repo_digests = json.loads(result.stdout.strip())
    except json.JSONDecodeError as exc:
        raise DigestMismatchError(
            f"could not parse `docker image inspect` output for {digest_ref}: {exc}"
        ) from exc

    if not isinstance(repo_digests, list) or not any(expected_digest in rd for rd in repo_digests):
        raise DigestMismatchError(
            f"pulled image's RepoDigests {repo_digests!r} does not contain the expected digest "
            f"{expected_digest}."
        )


# ---------------------------------------------------------------------
# Container lifecycle
# ---------------------------------------------------------------------


def _is_no_such_container(result: subprocess.CompletedProcess[str]) -> bool:
    stderr = result.stderr.lower()
    return "no such object" in stderr or "no such container" in stderr


def _container_exists(name: str) -> bool:
    """True/False only when Docker gives a definite answer. Any other
    failure (a timeout, the daemon being unreachable) raises instead of
    being read as "doesn't exist" - that misreading is what once made a
    deployment skip setting the running container aside and then collide
    with it by name (see _LIFECYCLE_TIMEOUT_SECONDS)."""
    result = _docker("inspect", name, "--format", "{{.Id}}")
    if result.returncode == 0:
        return True
    if _is_no_such_container(result):
        return False
    raise DockerCommandError(
        f"could not determine whether container {name} exists: {result.stderr.strip()}"
    )


def _container_running(name: str) -> bool:
    result = _docker("inspect", name, "--format", "{{.State.Running}}")
    return result.returncode == 0 and result.stdout.strip() == "true"


def _stop_if_exists(name: str) -> None:
    if not _container_exists(name):
        return
    result = _docker("stop", "-t", str(_STOP_GRACE_SECONDS), name, timeout=_STOP_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise DockerCommandError(f"docker stop {name} failed: {result.stderr.strip()}")


def _remove_if_exists(name: str) -> None:
    if not _container_exists(name):
        return
    result = _docker("rm", "-f", name)
    if result.returncode != 0:
        raise DockerCommandError(f"docker rm {name} failed: {result.stderr.strip()}")


def _rename(old: str, new: str) -> None:
    result = _docker("rename", old, new)
    if result.returncode != 0:
        raise DockerCommandError(f"docker rename {old} -> {new} failed: {result.stderr.strip()}")


def _start(name: str) -> None:
    result = _docker("start", name)
    if result.returncode != 0:
        logger.error("docker start %s failed: %s", name, result.stderr.strip())


def _shared_state_args() -> list[str]:
    """Share this agent's state directory with the container, as this
    agent's own user.

    The dashboard inside the container talks to the Arduino only through
    files in that directory (motor requests/results/state, live sensor
    readings) - jetstan-agent's serial link is the only thing that ever
    touches the port. Running the container as the same uid:gid means
    files written on either side are readable and writable by the other;
    the image's own user (uid 1000) would otherwise get "Permission
    denied" on a directory owned by the agent's account.
    """
    state_dir = _STATE_DIR.as_posix()
    args = ["-v", f"{state_dir}:{state_dir}"]
    getuid = getattr(os, "getuid", None)  # absent on Windows (dev/test machines)
    getgid = getattr(os, "getgid", None)
    if getuid is not None and getgid is not None:
        args += ["--user", f"{getuid()}:{getgid()}"]
    return args


def _run_new_container(digest_ref: str) -> None:
    result = _docker(
        "run",
        "-d",
        "--name",
        _CONTAINER_NAME,
        "--restart",
        "unless-stopped",
        "-p",
        f"{_HEALTH_CHECK_PORT}:{_HEALTH_CHECK_PORT}",
        *_shared_state_args(),
        digest_ref,
        timeout=_RUN_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise DockerCommandError(f"docker run failed: {result.stderr.strip()}")


def _wait_for_healthy(
    timeout_seconds: float = _HEALTH_CHECK_TIMEOUT_SECONDS,
) -> bool:
    """Poll the vehicle software's own existing health endpoint until it
    reports the ONNX model loaded, or give up. Mirrors
    software/docker/smoke_test.py's own polling logic (that script is
    the existing, already-established health-check convention for this
    exact image - see this module's own docstring on why an unrelated
    protocol was never invented here)."""
    deadline = time.monotonic() + timeout_seconds
    url = f"http://127.0.0.1:{_HEALTH_CHECK_PORT}{_HEALTH_CHECK_PATH}"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status == 200:
                    body = json.loads(response.read())
                    if body.get("model_loaded") is True:
                        return True
        except (urllib.error.URLError, ConnectionError, TimeoutError, ValueError, OSError):
            pass
        time.sleep(_HEALTH_CHECK_POLL_INTERVAL_SECONDS)
    return False


# ---------------------------------------------------------------------
# State
# ---------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_state() -> dict[str, Any]:
    return {
        "schema_version": _STATE_SCHEMA_VERSION,
        "active": None,
        "previous": None,
        "status": "never_deployed",
        "last_deployment_at": None,
        "last_failure_reason": None,
    }


def _read_state() -> dict[str, Any]:
    """Fails open to a fresh default state on any read/parse problem -
    same "corrupt/missing state is never a crash source" contract
    updater.py's own read_marker()-equivalent logic already follows."""
    try:
        raw = json.loads(_STATE_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return _default_state()

    if raw.get("schema_version") != _STATE_SCHEMA_VERSION:
        # v1 is the only schema that has ever existed, so there is
        # nothing to migrate FROM yet - this branch exists so a future
        # schema bump has an explicit, intentional place to add
        # backward-compatible field translation, rather than silently
        # misreading old-shaped data under new field names. An
        # unrecognized version falls back to a fresh default (never a
        # crash) until that migration is written.
        logger.warning(
            "Unrecognized docker_deployment_state.json schema_version=%r; starting fresh.",
            raw.get("schema_version"),
        )
        return _default_state()
    return raw


def _write_state(state: dict[str, Any]) -> None:
    try:
        atomic_write(_STATE_PATH, json.dumps(state))
    except OSError:
        logger.exception("Failed to persist Docker deployment state.")


def _record_failure(reason: str, *, rolled_back: bool) -> None:
    state = _read_state()
    state["status"] = "rolled_back" if rolled_back else "failed"
    state["last_deployment_at"] = _now_iso()
    state["last_failure_reason"] = reason
    _write_state(state)


# ---------------------------------------------------------------------
# Top-level orchestration
# ---------------------------------------------------------------------


def apply_deployment(*, image: str | None, version: str | None, digest: str | None) -> None:
    """Entry point called by message_router.py's Docker deployment
    handler. Never raises - every failure path logs clearly and records
    diagnostic state, matching this project's "a bad message/deployment
    must never crash the agent" convention (see message_router.py's own
    ``route_message`` docstring)."""
    try:
        image, version, digest, config = _validate_message(image, version, digest)
    except InvalidDeploymentMessageError:
        logger.exception("Rejecting Docker deployment message.")
        return

    logger.info("Docker deployment starting: image=%s version=%s digest=%s", image, version, digest)
    digest_ref = f"{config.image}@{digest}"

    state = _read_state()
    state["status"] = "deploying"
    _write_state(state)

    try:
        with _docker_credentials(config) as env:
            _pull(digest_ref, env)
    except (GHCRAuthenticationError, DockerCommandError) as exc:
        logger.error("Docker pull failed: %s", exc)
        _record_failure(f"pull failed: {exc}", rolled_back=False)
        return

    try:
        _verify_pulled_digest(digest_ref, digest)
    except DigestMismatchError as exc:
        logger.error("Digest verification failed: %s", exc)
        _record_failure(f"digest verification failed: {exc}", rolled_back=False)
        return

    previous = state.get("active")

    try:
        old_existed = _container_exists(_CONTAINER_NAME)
        if old_existed:
            # Stop + preserve the old container ONLY now, after the new
            # image is pulled and verified - never before (see module
            # docstring's rollback-atomicity requirement). Every step
            # here must verifiably succeed: the new container is only
            # started once the old one is confirmed out of the way under
            # _PREVIOUS_CONTAINER_NAME.
            _stop_if_exists(_CONTAINER_NAME)
            _remove_if_exists(_PREVIOUS_CONTAINER_NAME)  # clear any stale leftover
            _rename(_CONTAINER_NAME, _PREVIOUS_CONTAINER_NAME)
    except DockerCommandError as exc:
        logger.error(
            "Could not safely set aside the current container; aborting deployment of %s "
            "without starting it: %s",
            version,
            exc,
        )
        _restart_current_container()
        _record_failure(f"aborted before switching containers: {exc}", rolled_back=False)
        return

    try:
        _run_new_container(digest_ref)
    except DockerCommandError as exc:
        logger.error("Failed to start new container: %s", exc)
        _rollback(old_existed, previous, reason=f"container start failed: {exc}")
        return

    if not _wait_for_healthy():
        logger.error("New container failed its health check within the timeout; rolling back.")
        _rollback(old_existed, previous, reason="health check failed")
        return

    if old_existed:
        try:
            _remove_if_exists(_PREVIOUS_CONTAINER_NAME)
        except DockerCommandError as exc:
            # The new version is already live and healthy - a leftover
            # "-previous" container is untidy, not a reason to fail.
            # The next deployment clears it before reusing the name.
            logger.warning("Could not remove %s after a successful deployment: %s", _PREVIOUS_CONTAINER_NAME, exc)

    _write_state(
        {
            "schema_version": _STATE_SCHEMA_VERSION,
            "active": {
                "version": version,
                "image": image,
                "digest": digest,
                "container_name": _CONTAINER_NAME,
            },
            "previous": previous,
            "status": "active",
            "last_deployment_at": _now_iso(),
            "last_failure_reason": None,
        }
    )
    logger.info("Docker deployment of %s succeeded and is now active.", version)


def _restart_current_container() -> None:
    """Best-effort, never raises: make sure whatever is named
    _CONTAINER_NAME is running again after a deployment aborted before
    any switch happened. `docker start` on an already-running container
    is a no-op; a container stopped by an explicit `docker stop` is NOT
    restarted by Docker's own `--restart unless-stopped` policy, so this
    must be done explicitly."""
    try:
        if _container_exists(_CONTAINER_NAME):
            _start(_CONTAINER_NAME)
            if not _wait_for_healthy():
                logger.error(
                    "CRITICAL: %s did not report healthy after an aborted deployment. "
                    "Manual intervention needed.",
                    _CONTAINER_NAME,
                )
    except Exception:  # noqa: BLE001 - recovery path must never raise
        logger.exception("CRITICAL: could not restart %s after an aborted deployment.", _CONTAINER_NAME)


def _move_failed_container_aside() -> None:
    """Preserve the failed NEW container as _FAILED_CONTAINER_NAME for
    diagnostics. If it can't be renamed, force-remove it instead -
    restoring the previous version needs the name free, and that matters
    more than keeping the failed one around. Raises DockerCommandError
    only if the name still can't be freed."""
    try:
        _stop_if_exists(_CONTAINER_NAME)
        _remove_if_exists(_FAILED_CONTAINER_NAME)  # clear any earlier diagnostic leftover
        if _container_exists(_CONTAINER_NAME):
            _rename(_CONTAINER_NAME, _FAILED_CONTAINER_NAME)
    except DockerCommandError as exc:
        logger.error("Could not preserve the failed container (%s); force-removing it.", exc)
        _remove_if_exists(_CONTAINER_NAME)


def _rollback(old_existed: bool, previous: dict[str, Any] | None, *, reason: str) -> None:
    """Stop/preserve the failed new container for diagnostics, restore
    the previous one (if any), and record what happened. Never raises -
    called only from apply_deployment's own already-caught failure
    paths."""
    try:
        if old_existed and not _container_exists(_PREVIOUS_CONTAINER_NAME):
            # apply_deployment only starts a new container after the old
            # one is verifiably renamed to _PREVIOUS_CONTAINER_NAME, so
            # this should be unreachable. If it ever happens, whatever is
            # named _CONTAINER_NAME may be the ORIGINAL container - never
            # move it aside (that is exactly how an earlier version of
            # this code left a device with nothing running).
            logger.error(
                "Rollback found no %s container; leaving %s in place and making sure it runs.",
                _PREVIOUS_CONTAINER_NAME,
                _CONTAINER_NAME,
            )
            _start(_CONTAINER_NAME)
            restored_ok = _wait_for_healthy()
        else:
            _move_failed_container_aside()
            if old_existed:
                _rename(_PREVIOUS_CONTAINER_NAME, _CONTAINER_NAME)
                _start(_CONTAINER_NAME)
                restored_ok = _wait_for_healthy()
            else:
                logger.warning(
                    "Rollback triggered on a device's very first Docker deployment - there is no "
                    "previous container to restore. Reason: %s",
                    reason,
                )
                restored_ok = True
    except Exception as exc:  # noqa: BLE001 - rollback must never raise
        logger.exception("Rollback could not complete: %s", exc)
        restored_ok = False

    if old_existed and not restored_ok:
        logger.error(
            "CRITICAL: restored previous container also failed its health check after rollback "
            "(reason for the new deployment's own failure: %s). Manual intervention needed.",
            reason,
        )

    _record_failure(reason, rolled_back=old_existed)


def reconcile_on_startup() -> None:
    """Best-effort: on agent startup, confirm the container Docker is
    actually running matches what persisted state says should be
    active, and start it if it isn't (e.g. after a reboot, before
    Docker's own ``--restart unless-stopped`` policy has caught up, or
    if it never did). Mirrors ``cli.py``'s own
    ``_run_deployment_pipeline()`` convention: optional, self-contained,
    never blocks or crashes agent startup - a device that has never
    used the Docker path, or where Docker itself isn't installed, is a
    silent no-op.
    """
    try:
        state = _read_state()
        active = state.get("active")
        if active is None:
            return

        if not _docker_available():
            logger.warning(
                "Docker deployment state exists (active version %s) but the `docker` command is "
                "not available on this device.",
                active.get("version"),
            )
            return

        if _container_running(_CONTAINER_NAME):
            return

        if _container_exists(_CONTAINER_NAME):
            logger.info(
                "Reconciling Docker container state after restart: starting %s (version %s).",
                _CONTAINER_NAME,
                active.get("version"),
            )
            _start(_CONTAINER_NAME)
            return

        logger.warning(
            "Persisted state says version %s should be active, but no '%s' container exists "
            "locally - cannot reconcile without a fresh deployment.",
            active.get("version"),
            _CONTAINER_NAME,
        )
    except Exception:  # noqa: BLE001 - startup reconciliation must never crash the agent
        logger.exception("Docker deployment state reconciliation failed; continuing startup.")
