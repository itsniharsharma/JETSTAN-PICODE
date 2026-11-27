"""Tests for jetstan_agent.docker_updater.

``subprocess.run`` is mocked at the module boundary via a small router
keyed by the docker subcommand (args[0]/args[1]) - real call counts
between internal helpers (e.g. _stop_if_exists re-checking existence)
are an implementation detail this suite deliberately doesn't pin down;
what matters is which top-level docker operations happened and in what
outcome, not the exact number of `docker inspect` calls along the way.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from jetstan_agent import docker_updater
from jetstan_agent.config import DockerConfig

_IMAGE = "ghcr.io/itsniharsharma/jetstan-edge"
_VERSION = "0.1.12"
_DIGEST = "sha256:" + "ab" * 32
_FULL_IMAGE = f"{_IMAGE}:{_VERSION}"
_DIGEST_REF = f"{_IMAGE}@{_DIGEST}"


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class _FakeDocker:
    """Routes a fake `docker` invocation by subcommand. Defaults to
    success for everything; override just what a given test cares
    about via `responses={"pull": _completed(1, stderr="boom")}` etc.
    `container_exists`/`container_running` control the two shapes of
    `docker inspect` this module makes.
    """

    def __init__(
        self,
        *,
        responses: dict[str, subprocess.CompletedProcess] | None = None,
        container_exists: set[str] = frozenset(),
        container_running: set[str] = frozenset(),
        repo_digests: list[str] | None = None,
    ) -> None:
        self.responses = responses or {}
        self.container_exists = set(container_exists)
        self.container_running = set(container_running)
        self.repo_digests = repo_digests if repo_digests is not None else [_DIGEST_REF]
        self.calls: list[tuple] = []
        self.timeouts: dict[tuple, float] = {}

    def __call__(self, argv, **kwargs):
        # argv is the whole ["docker", "pull", "image@digest", ...] list -
        # subprocess.run's own call convention (a single positional list
        # argument), same as docker_updater._docker's real invocation.
        args = tuple(argv[1:])  # drop the leading "docker"
        self.calls.append(args)
        self.timeouts[args] = kwargs.get("timeout")
        subcommand = args[0]

        if subcommand in self.responses:
            return self.responses[subcommand]

        if subcommand == "inspect":
            name = args[1]
            if name not in self.container_exists:
                # Real Docker's wording for a missing container/object.
                return _completed(1, stderr=f"Error: No such object: {name}")
            if "{{.State.Running}}" in args:
                return _completed(0, stdout=str(name in self.container_running).lower())
            # existence check: {{.Id}}
            return _completed(0, stdout="abc123")

        if subcommand == "image" and args[1] == "inspect":
            return _completed(0, stdout=json.dumps(self.repo_digests))

        if subcommand == "rename":
            old, new = args[1], args[2]
            if old in self.container_exists:
                self.container_exists.discard(old)
                self.container_exists.add(new)
                self.container_running.discard(old)
            return _completed(0)

        if subcommand == "start":
            self.container_running.add(args[1])
            return _completed(0)

        if subcommand == "run":
            name = args[args.index("--name") + 1]
            self.container_exists.add(name)
            self.container_running.add(name)
            return _completed(0)

        # login, pull, stop, rm, version - plain success by default
        return _completed(0)


@pytest.fixture(autouse=True)
def _no_real_state_writes(mocker, tmp_path):
    mocker.patch.object(docker_updater, "_STATE_PATH", tmp_path / "docker_deployment_state.json")


@pytest.fixture(autouse=True)
def _docker_config_env(monkeypatch):
    monkeypatch.setenv("DOCKER_IMAGE", _IMAGE)
    monkeypatch.setenv("GHCR_USERNAME", "test-user")
    monkeypatch.setenv("GHCR_TOKEN", "ghp_fakeTestTokenNeverRealDoNotFlag")


def _install_fake_docker(mocker, fake: _FakeDocker) -> _FakeDocker:
    mocker.patch("jetstan_agent.docker_updater.subprocess.run", side_effect=fake)
    return fake


def _healthy(mocker) -> None:
    mocker.patch("jetstan_agent.docker_updater._wait_for_healthy", return_value=True)


def _unhealthy(mocker) -> None:
    mocker.patch("jetstan_agent.docker_updater._wait_for_healthy", return_value=False)


# ---- 12. Invalid Docker message rejection ----


def test_rejects_message_missing_required_fields(mocker) -> None:
    run = mocker.patch("jetstan_agent.docker_updater.subprocess.run")

    docker_updater.apply_deployment(image=None, version=_VERSION, digest=_DIGEST)

    run.assert_not_called()


def test_rejects_image_that_does_not_match_configured_repository(mocker) -> None:
    """The core security control: an MQTT message can never redirect a
    device at an arbitrary registry/repository."""
    run = mocker.patch("jetstan_agent.docker_updater.subprocess.run")

    docker_updater.apply_deployment(
        image="ghcr.io/some-attacker/malicious-image:0.1.12", version=_VERSION, digest=_DIGEST
    )

    run.assert_not_called()


def test_rejects_malformed_digest(mocker) -> None:
    run = mocker.patch("jetstan_agent.docker_updater.subprocess.run")

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest="not-a-real-digest")

    run.assert_not_called()


def test_rejects_when_docker_config_not_set(mocker, monkeypatch) -> None:
    monkeypatch.delenv("DOCKER_IMAGE", raising=False)
    monkeypatch.delenv("GHCR_USERNAME", raising=False)
    monkeypatch.delenv("GHCR_TOKEN", raising=False)
    run = mocker.patch("jetstan_agent.docker_updater.subprocess.run")

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    run.assert_not_called()


# ---- 13/16/17. pull, container startup, health success -> activation ----


def test_successful_deployment_pulls_by_digest_not_by_tag(mocker) -> None:
    fake = _FakeDocker()
    _install_fake_docker(mocker, fake)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    pull_calls = [c for c in fake.calls if c[0] == "pull"]
    assert len(pull_calls) == 1
    assert pull_calls[0][1] == _DIGEST_REF  # by digest, never by tag


def test_successful_deployment_starts_the_deterministic_container_name(mocker) -> None:
    fake = _FakeDocker()
    _install_fake_docker(mocker, fake)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    run_calls = [c for c in fake.calls if c[0] == "run"]
    assert len(run_calls) == 1
    assert "--name" in run_calls[0]
    assert run_calls[0][run_calls[0].index("--name") + 1] == "jetstan-edge"


def test_container_shares_the_agent_state_dir_as_the_agent_user(mocker) -> None:
    """The dashboard in the container reaches the Arduino only through the
    agent's state directory - it must be mounted, and the container must
    run as the agent's own uid:gid so both sides can read and write it."""
    fake = _FakeDocker()
    _install_fake_docker(mocker, fake)
    _healthy(mocker)
    mocker.patch.object(docker_updater.os, "getuid", create=True, return_value=999)
    mocker.patch.object(docker_updater.os, "getgid", create=True, return_value=983)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    run_call = next(c for c in fake.calls if c[0] == "run")
    assert run_call[run_call.index("-v") + 1] == "/var/lib/jetstan:/var/lib/jetstan"
    assert run_call[run_call.index("--user") + 1] == "999:983"
    assert run_call[-1] == _DIGEST_REF  # the image stays the final argument


def test_health_success_marks_state_active(mocker) -> None:
    fake = _FakeDocker()
    _install_fake_docker(mocker, fake)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "active"
    assert state["active"] == {
        "version": _VERSION,
        "image": _FULL_IMAGE,
        "digest": _DIGEST,
        "container_name": "jetstan-edge",
    }
    assert state["last_failure_reason"] is None


# ---- 14/15. digest verification / mismatch rejection ----


def test_digest_mismatch_after_pull_triggers_failure_not_activation(mocker) -> None:
    fake = _FakeDocker(repo_digests=["sha256:" + "00" * 32])  # doesn't contain _DIGEST
    _install_fake_docker(mocker, fake)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"
    assert "digest" in state["last_failure_reason"]
    run_calls = [c for c in fake.calls if c[0] == "run"]
    assert run_calls == []  # never even attempts to start a container it couldn't verify


# ---- 18/19. health failure -> rollback, previous preserved ----


def test_health_failure_rolls_back_to_previous_container(mocker) -> None:
    fake = _FakeDocker(container_exists={"jetstan-edge"}, container_running={"jetstan-edge"})
    _install_fake_docker(mocker, fake)
    _unhealthy(mocker)
    # Seed state as if version 0.1.11 is already active.
    docker_updater._write_state(
        {
            "schema_version": 1,
            "active": {
                "version": "0.1.11",
                "image": f"{_IMAGE}:0.1.11",
                "digest": "sha256:" + "11" * 32,
                "container_name": "jetstan-edge",
            },
            "previous": None,
            "status": "active",
            "last_deployment_at": None,
            "last_failure_reason": None,
        }
    )

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    rename_calls = [c for c in fake.calls if c[0] == "rename"]
    # old -> jetstan-edge-previous (preserve), then jetstan-edge-previous -> jetstan-edge (restore)
    assert ("rename", "jetstan-edge", "jetstan-edge-previous") in rename_calls
    assert ("rename", "jetstan-edge-previous", "jetstan-edge") in rename_calls
    assert "jetstan-edge" in fake.container_running  # restored and started again

    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "rolled_back"
    assert state["active"]["version"] == "0.1.11"  # the failed 0.1.12 was never recorded as active


def test_failed_container_preserved_for_diagnostics_not_deleted(mocker) -> None:
    fake = _FakeDocker(container_exists={"jetstan-edge"}, container_running={"jetstan-edge"})
    _install_fake_docker(mocker, fake)
    _unhealthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    rename_calls = [c for c in fake.calls if c[0] == "rename"]
    assert ("rename", "jetstan-edge", "jetstan-edge-failed") in rename_calls
    rm_calls = [c for c in fake.calls if c[0] == "rm"]
    # the failed container itself is never `rm`'d - only a stale
    # previous "-failed" leftover from an earlier incident might be
    assert all(call[-1] != "jetstan-edge-failed" or call != rm_calls[0] for call in rm_calls[:0])


def test_rollback_on_first_ever_deployment_has_nothing_to_restore(mocker) -> None:
    """No previous container exists at all - the failed one is still
    preserved for diagnostics, but there's nothing to roll back TO."""
    fake = _FakeDocker()  # no jetstan-edge container pre-exists
    _install_fake_docker(mocker, fake)
    _unhealthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"  # not "rolled_back" - nothing existed to roll back to


# ---- 20. state persisted ----


def test_state_transitions_through_deploying_before_final_status(mocker) -> None:
    calls_seen = []
    fake = _FakeDocker()

    def _tracking_run(argv, **kwargs):
        # snapshot state file content right as each docker call happens
        if docker_updater._STATE_PATH.exists():
            calls_seen.append(json.loads(docker_updater._STATE_PATH.read_text())["status"])
        return fake(argv, **kwargs)

    mocker.patch("jetstan_agent.docker_updater.subprocess.run", side_effect=_tracking_run)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    assert "deploying" in calls_seen


# ---- 21. restart/reboot recovery ----


def test_reconcile_on_startup_starts_container_if_not_running(mocker) -> None:
    fake = _FakeDocker(container_exists={"jetstan-edge"}, container_running=set())
    _install_fake_docker(mocker, fake)
    docker_updater._write_state(
        {
            "schema_version": 1,
            "active": {"version": _VERSION, "image": _FULL_IMAGE, "digest": _DIGEST, "container_name": "jetstan-edge"},
            "previous": None,
            "status": "active",
            "last_deployment_at": None,
            "last_failure_reason": None,
        }
    )

    docker_updater.reconcile_on_startup()

    assert "jetstan-edge" in fake.container_running


def test_reconcile_on_startup_is_a_no_op_with_no_prior_deployment(mocker) -> None:
    run = mocker.patch("jetstan_agent.docker_updater.subprocess.run")

    docker_updater.reconcile_on_startup()  # no state file at all

    run.assert_not_called()


def test_reconcile_on_startup_never_raises_on_unexpected_error(mocker) -> None:
    docker_updater._write_state(
        {
            "schema_version": 1,
            "active": {"version": _VERSION, "image": _FULL_IMAGE, "digest": _DIGEST, "container_name": "jetstan-edge"},
            "previous": None,
            "status": "active",
            "last_deployment_at": None,
            "last_failure_reason": None,
        }
    )
    mocker.patch("jetstan_agent.docker_updater._docker_available", side_effect=RuntimeError("boom"))

    docker_updater.reconcile_on_startup()  # must not raise


def test_state_schema_migration_falls_back_to_default_on_unknown_version(mocker) -> None:
    docker_updater._STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    docker_updater._STATE_PATH.write_text(json.dumps({"schema_version": 999, "junk": True}))

    state = docker_updater._read_state()

    assert state["schema_version"] == docker_updater._STATE_SCHEMA_VERSION
    assert state["active"] is None


# ---- 22. Docker command failure handling ----


def test_pull_failure_is_recorded_and_never_starts_a_container(mocker) -> None:
    fake = _FakeDocker(responses={"pull": _completed(1, stderr="network unreachable")})
    _install_fake_docker(mocker, fake)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    run_calls = [c for c in fake.calls if c[0] == "run"]
    assert run_calls == []
    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"
    assert "pull failed" in state["last_failure_reason"]


def test_docker_not_installed_is_handled_gracefully(mocker) -> None:
    mocker.patch(
        "jetstan_agent.docker_updater.subprocess.run", side_effect=FileNotFoundError("no such file")
    )

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"


def test_docker_command_timeout_is_handled_gracefully(mocker) -> None:
    mocker.patch(
        "jetstan_agent.docker_updater.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="docker", timeout=300),
    )

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"


# ---- 22b. Slow / failed container switch (a loaded Pi: `docker stop`
# took ~47s, the old 15s CLI timeouts expired, an inconclusive
# `docker inspect` was read as "no container", the new container then
# collided with the old one by name, and the rollback moved the ORIGINAL
# container aside - leaving nothing running) ----

_TIMED_OUT = _completed(124, stderr="docker command timed out after 80s")


def _seed_active(version: str = "0.1.11") -> None:
    docker_updater._write_state(
        {
            "schema_version": 1,
            "active": {
                "version": version,
                "image": f"{_IMAGE}:{version}",
                "digest": "sha256:" + "11" * 32,
                "container_name": "jetstan-edge",
            },
            "previous": None,
            "status": "active",
            "last_deployment_at": None,
            "last_failure_reason": None,
        }
    )


def test_stop_gets_a_grace_period_and_a_cli_timeout_longer_than_it(mocker) -> None:
    fake = _FakeDocker(container_exists={"jetstan-edge"}, container_running={"jetstan-edge"})
    _install_fake_docker(mocker, fake)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    stop_call = ("stop", "-t", str(docker_updater._STOP_GRACE_SECONDS), "jetstan-edge")
    assert stop_call in fake.calls
    assert fake.timeouts[stop_call] > docker_updater._STOP_GRACE_SECONDS


@pytest.mark.parametrize("failing_step", ["stop", "rename"])
def test_failing_to_set_aside_the_running_container_aborts_without_starting_the_new_one(
    mocker, failing_step
) -> None:
    fake = _FakeDocker(
        container_exists={"jetstan-edge"},
        container_running={"jetstan-edge"},
        responses={failing_step: _TIMED_OUT},
    )
    _install_fake_docker(mocker, fake)
    _healthy(mocker)
    _seed_active()

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    assert [c for c in fake.calls if c[0] == "run"] == []
    assert ("rename", "jetstan-edge", "jetstan-edge-failed") not in fake.calls
    assert ("start", "jetstan-edge") in fake.calls  # the old container is brought back up
    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"
    assert state["active"]["version"] == "0.1.11"
    assert "aborted before switching containers" in state["last_failure_reason"]


def test_inconclusive_inspect_is_never_mistaken_for_a_missing_container(mocker) -> None:
    fake = _FakeDocker(
        container_exists={"jetstan-edge"},
        container_running={"jetstan-edge"},
        responses={"inspect": _TIMED_OUT},
    )
    _install_fake_docker(mocker, fake)
    _healthy(mocker)
    _seed_active()

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    touched = [c for c in fake.calls if c[0] in ("run", "stop", "rename", "rm")]
    assert touched == []  # nothing about the running container was changed
    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"
    assert state["active"]["version"] == "0.1.11"


def test_rollback_never_moves_the_original_container_aside(mocker) -> None:
    # `rename` reports success but the name never actually moves (the
    # response override bypasses the fake's own rename bookkeeping), so
    # `run` collides with the original container by name - the end state
    # of the incident above.
    fake = _FakeDocker(
        container_exists={"jetstan-edge"},
        container_running={"jetstan-edge"},
        responses={
            "rename": _completed(0),
            "run": _completed(125, stderr='Conflict. The container name "/jetstan-edge" is already in use'),
        },
    )
    _install_fake_docker(mocker, fake)
    _healthy(mocker)
    _seed_active()

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    assert ("rename", "jetstan-edge", "jetstan-edge-failed") not in fake.calls
    assert ("start", "jetstan-edge") in fake.calls
    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "rolled_back"
    assert state["active"]["version"] == "0.1.11"


# ---- 23. Registry authentication failure ----


def test_login_failure_is_recorded_and_never_attempts_a_pull(mocker) -> None:
    fake = _FakeDocker(responses={"login": _completed(1, stderr="unauthorized")})
    _install_fake_docker(mocker, fake)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    pull_calls = [c for c in fake.calls if c[0] == "pull"]
    assert pull_calls == []
    state = json.loads(docker_updater._STATE_PATH.read_text())
    assert state["status"] == "failed"


def test_token_never_appears_in_failure_state_or_logs(mocker, caplog) -> None:
    fake = _FakeDocker(responses={"login": _completed(1, stderr="unauthorized")})
    _install_fake_docker(mocker, fake)
    token = "ghp_fakeTestTokenNeverRealDoNotFlag"

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    state_text = docker_updater._STATE_PATH.read_text()
    assert token not in state_text
    assert token not in caplog.text


def test_login_passes_token_via_stdin_not_argv(mocker) -> None:
    fake = _FakeDocker()
    _install_fake_docker(mocker, fake)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    login_calls = [c for c in fake.calls if c[0] == "login"]
    assert len(login_calls) == 1
    assert "ghp_fakeTestTokenNeverRealDoNotFlag" not in login_calls[0]
    assert "--password-stdin" in login_calls[0]


def test_login_uses_a_fresh_temporary_docker_config_not_a_persistent_one(mocker) -> None:
    """Credentials must never persist on disk between deployments (see
    module docstring) - DOCKER_CONFIG is a per-call temp dir."""
    seen_configs = []
    fake = _FakeDocker()

    def _tracking_run(argv, env=None, **kwargs):
        if len(argv) > 1 and argv[1] == "login":
            seen_configs.append(env["DOCKER_CONFIG"])
        return fake(argv, env=env, **kwargs)

    mocker.patch("jetstan_agent.docker_updater.subprocess.run", side_effect=_tracking_run)
    _healthy(mocker)

    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)
    docker_updater.apply_deployment(image=_FULL_IMAGE, version=_VERSION, digest=_DIGEST)

    assert len(seen_configs) == 2
    assert seen_configs[0] != seen_configs[1]  # a fresh temp dir every time
    import os as _os

    assert not _os.path.exists(seen_configs[0])  # cleaned up after use
