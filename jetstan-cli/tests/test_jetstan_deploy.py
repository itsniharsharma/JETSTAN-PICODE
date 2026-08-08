"""Tests for jetstan_cli.jetstan_deploy.

Every OS-facing call (subprocess, network, MQTT publish) is mocked -
this is a dev-machine tool that talks to real PyPI and a real broker,
neither of which a test should ever touch. No test here mocks
`jetstan_agent` - the module under test no longer imports it at all.
"""

from __future__ import annotations

import subprocess
import urllib.error
import zipfile

import pytest

from jetstan_cli import jetstan_deploy
from jetstan_cli.jetstan_deploy import PackageTarget


def _completed(returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode)


def _write_wheel(path, *, name: str = "jetstan-agent", version: str = "1.2.3") -> None:
    metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
    dist_info = f"{name.replace('-', '_')}-{version}.dist-info"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", metadata)


@pytest.fixture
def target(tmp_path) -> PackageTarget:
    source_dir = tmp_path / "jetstan-agent"
    source_dir.mkdir()
    (source_dir / "pyproject.toml").write_text('[project]\nname = "jetstan-agent"\nversion = "1.2.3"\n')
    return PackageTarget(name="jetstan-agent", source_dir=source_dir)


def test_packages_registry_resolves_agent_and_cli_to_distinct_directories() -> None:
    assert jetstan_deploy.PACKAGES["agent"].name == "jetstan-agent"
    assert jetstan_deploy.PACKAGES["cli"].name == "jetstan-cli"
    assert jetstan_deploy.PACKAGES["agent"].source_dir != jetstan_deploy.PACKAGES["cli"].source_dir


def test_read_version_reads_from_the_targets_own_pyproject(target) -> None:
    assert jetstan_deploy.read_version(target) == "1.2.3"


def test_version_already_published_true_on_200(mocker) -> None:
    response = mocker.MagicMock()
    response.status = 200
    response.__enter__.return_value = response
    mocker.patch("jetstan_cli.jetstan_deploy.urllib.request.urlopen", return_value=response)

    assert jetstan_deploy.version_already_published("jetstan-agent", "1.2.3") is True


def test_version_already_published_false_on_404(mocker) -> None:
    mocker.patch(
        "jetstan_cli.jetstan_deploy.urllib.request.urlopen",
        side_effect=urllib.error.HTTPError("url", 404, "not found", {}, None),
    )

    assert jetstan_deploy.version_already_published("jetstan-agent", "1.2.3") is False


def test_version_already_published_false_on_network_error(mocker) -> None:
    mocker.patch(
        "jetstan_cli.jetstan_deploy.urllib.request.urlopen",
        side_effect=urllib.error.URLError("network down"),
    )

    assert jetstan_deploy.version_already_published("jetstan-agent", "1.2.3") is False


def test_run_tests_raises_on_failure(mocker) -> None:
    mocker.patch("jetstan_cli.jetstan_deploy.subprocess.run", return_value=_completed(1))

    with pytest.raises(jetstan_deploy.DeployError):
        jetstan_deploy.run_tests()


def test_run_tests_passes_on_success(mocker) -> None:
    mocker.patch("jetstan_cli.jetstan_deploy.subprocess.run", return_value=_completed(0))
    jetstan_deploy.run_tests()  # must not raise


def test_clean_and_build_removes_stale_dirs_and_builds_from_the_targets_own_directory(target, mocker) -> None:
    target.dist_dir.mkdir(parents=True)
    (target.dist_dir / "stale-0.0.1-py3-none-any.whl").write_bytes(b"stale")
    run = mocker.patch("jetstan_cli.jetstan_deploy.subprocess.run", return_value=_completed(0))

    jetstan_deploy.clean_and_build(target)

    assert not target.dist_dir.exists()
    assert "build" in run.call_args.args[0]
    # The exact bug this module exists to prevent: building must happen
    # inside the target's own source directory, never the repo root.
    assert run.call_args.kwargs["cwd"] == target.source_dir


def test_clean_and_build_raises_on_build_failure(target, mocker) -> None:
    mocker.patch("jetstan_cli.jetstan_deploy.subprocess.run", return_value=_completed(1))

    with pytest.raises(jetstan_deploy.DeployError):
        jetstan_deploy.clean_and_build(target)


def test_verify_dist_matches_version_raises_when_no_wheel(target) -> None:
    target.dist_dir.mkdir(parents=True)

    with pytest.raises(jetstan_deploy.DeployError, match="found 0"):
        jetstan_deploy.verify_dist_matches_version(target, "1.2.3")


def test_verify_dist_matches_version_raises_on_stale_extra_wheel(target) -> None:
    target.dist_dir.mkdir(parents=True)
    (target.dist_dir / "jetstan_agent-1.2.3-py3-none-any.whl").write_bytes(b"x")
    (target.dist_dir / "jetstan_agent-1.2.2-py3-none-any.whl").write_bytes(b"x")

    with pytest.raises(jetstan_deploy.DeployError, match="found 2"):
        jetstan_deploy.verify_dist_matches_version(target, "1.2.3")


def test_verify_dist_matches_version_raises_on_version_mismatch(target) -> None:
    target.dist_dir.mkdir(parents=True)
    (target.dist_dir / "jetstan_agent-9.9.9-py3-none-any.whl").write_bytes(b"x")

    with pytest.raises(jetstan_deploy.DeployError, match="does not match"):
        jetstan_deploy.verify_dist_matches_version(target, "1.2.3")


def test_verify_dist_matches_version_returns_path_on_success(target) -> None:
    target.dist_dir.mkdir(parents=True)
    wheel = target.dist_dir / "jetstan_agent-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"x")

    assert jetstan_deploy.verify_dist_matches_version(target, "1.2.3") == wheel


# --- verify_release_identity: the new safety check (the direct fix for
# the incident - a decoy pyproject.toml silently producing a same-named
# wheel) ---


def test_verify_release_identity_passes_when_everything_agrees(target, tmp_path) -> None:
    wheel = tmp_path / "jetstan_agent-1.2.3-py3-none-any.whl"
    _write_wheel(wheel, name="jetstan-agent", version="1.2.3")

    jetstan_deploy.verify_release_identity(target, "1.2.3", wheel)  # must not raise


def test_verify_release_identity_raises_when_pyproject_name_disagrees(target, tmp_path) -> None:
    target.pyproject_path.write_text('[project]\nname = "something-else"\nversion = "1.2.3"\n')
    wheel = tmp_path / "jetstan_agent-1.2.3-py3-none-any.whl"
    _write_wheel(wheel, name="jetstan-agent", version="1.2.3")

    with pytest.raises(jetstan_deploy.DeployError, match="Identity mismatch"):
        jetstan_deploy.verify_release_identity(target, "1.2.3", wheel)


def test_verify_release_identity_raises_when_wheel_metadata_name_disagrees(target, tmp_path) -> None:
    wheel = tmp_path / "jetstan_agent-1.2.3-py3-none-any.whl"
    _write_wheel(wheel, name="some-other-package", version="1.2.3")

    with pytest.raises(jetstan_deploy.DeployError, match="Identity mismatch"):
        jetstan_deploy.verify_release_identity(target, "1.2.3", wheel)


def test_verify_release_identity_raises_when_wheel_metadata_version_disagrees(target, tmp_path) -> None:
    wheel = tmp_path / "jetstan_agent-1.2.3-py3-none-any.whl"
    _write_wheel(wheel, name="jetstan-agent", version="9.9.9")

    with pytest.raises(jetstan_deploy.DeployError, match="Identity mismatch"):
        jetstan_deploy.verify_release_identity(target, "1.2.3", wheel)


def test_verify_release_identity_raises_when_filename_disagrees(target, tmp_path) -> None:
    wheel = tmp_path / "something_else-1.2.3-py3-none-any.whl"
    _write_wheel(wheel, name="jetstan-agent", version="1.2.3")

    with pytest.raises(jetstan_deploy.DeployError, match="Identity mismatch"):
        jetstan_deploy.verify_release_identity(target, "1.2.3", wheel)


def test_twine_upload_raises_on_failure(mocker, tmp_path) -> None:
    mocker.patch("jetstan_cli.jetstan_deploy.subprocess.run", return_value=_completed(1))

    with pytest.raises(jetstan_deploy.DeployError):
        jetstan_deploy.twine_upload(tmp_path / "fake.whl")


# --- MQTT publish: self-contained, no jetstan_agent import ---


def test_publish_ota_message_raises_when_mqtt_env_missing(monkeypatch) -> None:
    monkeypatch.delenv("MQTT_HOST", raising=False)
    monkeypatch.delenv("MQTT_USERNAME", raising=False)
    monkeypatch.delenv("MQTT_PASSWORD", raising=False)

    with pytest.raises(jetstan_deploy.DeployError, match="OTA trigger"):
        jetstan_deploy.publish_ota_message("1.2.3")


def test_publish_ota_message_publishes_expected_payload(monkeypatch, mocker) -> None:
    monkeypatch.setenv("MQTT_HOST", "broker.example.com")
    monkeypatch.setenv("MQTT_USERNAME", "u")
    monkeypatch.setenv("MQTT_PASSWORD", "p")
    monkeypatch.delenv("MQTT_PORT", raising=False)
    monkeypatch.delenv("MQTT_TOPIC", raising=False)
    single = mocker.patch("paho.mqtt.publish.single")

    jetstan_deploy.publish_ota_message("1.2.3")

    single.assert_called_once()
    call = single.call_args
    assert call.args[0] == "jetstan/demo/update"
    assert call.kwargs["hostname"] == "broker.example.com"
    assert call.kwargs["auth"] == {"username": "u", "password": "p"}
    assert '"version": "1.2.3"' in call.kwargs["payload"]
    assert '"type": "ota.available"' in call.kwargs["payload"]
    # No explicit client_id: must not collide with (and disconnect) the
    # long-running agent's own "jetstan-agent" connection.
    assert "client_id" not in call.kwargs


# --- main(): end-to-end orchestration ---


@pytest.fixture
def wired(target, mocker) -> PackageTarget:
    """Temporarily point the "agent" entry in the real PACKAGES registry
    at a tmp_path-based target, so main() (which looks the target up via
    `jetstan_deploy.PACKAGES[args.package]`) exercises the same isolated
    fixture the rest of this file uses."""
    mocker.patch.dict(jetstan_deploy.PACKAGES, {"agent": target})
    return target


def test_main_requires_an_explicit_package_argument() -> None:
    with pytest.raises(SystemExit):
        jetstan_deploy.main([])


def test_main_aborts_when_version_already_published(wired, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=True)
    run_tests = mocker.patch.object(jetstan_deploy, "run_tests")

    assert jetstan_deploy.main(["--package", "agent"]) == 1
    run_tests.assert_not_called()


def test_main_dry_run_stops_before_upload(wired, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=wired.dist_dir / "x.whl"
    )
    mocker.patch.object(jetstan_deploy, "verify_release_identity")
    upload = mocker.patch.object(jetstan_deploy, "twine_upload")
    publish = mocker.patch.object(jetstan_deploy, "publish_ota_message")

    assert jetstan_deploy.main(["--package", "agent", "--dry-run"]) == 0

    upload.assert_not_called()
    publish.assert_not_called()


def test_main_skip_tests_flag_skips_test_suite(wired, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    run_tests = mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=wired.dist_dir / "x.whl"
    )
    mocker.patch.object(jetstan_deploy, "verify_release_identity")

    jetstan_deploy.main(["--package", "agent", "--dry-run", "--skip-tests"])

    run_tests.assert_not_called()


def test_main_declined_confirmation_aborts_without_uploading(wired, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=wired.dist_dir / "x.whl"
    )
    mocker.patch.object(jetstan_deploy, "verify_release_identity")
    mocker.patch("builtins.input", return_value="n")
    upload = mocker.patch.object(jetstan_deploy, "twine_upload")

    assert jetstan_deploy.main(["--package", "agent"]) == 1
    upload.assert_not_called()


def test_main_happy_path_runs_every_step_in_order_for_agent(wired, mocker) -> None:
    calls: list[str] = []
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests", side_effect=lambda: calls.append("test"))
    mocker.patch.object(
        jetstan_deploy, "clean_and_build", side_effect=lambda t: calls.append("build")
    )
    mocker.patch.object(
        jetstan_deploy,
        "verify_dist_matches_version",
        side_effect=lambda t, v: (calls.append("verify_dist"), wired.dist_dir / "x.whl")[1],
    )
    mocker.patch.object(
        jetstan_deploy,
        "verify_release_identity",
        side_effect=lambda t, v, w: calls.append("verify_identity"),
    )
    mocker.patch.object(jetstan_deploy, "twine_upload", side_effect=lambda p: calls.append("upload"))
    mocker.patch.object(
        jetstan_deploy, "wait_for_propagation", side_effect=lambda s: calls.append("wait")
    )
    mocker.patch.object(
        jetstan_deploy, "publish_ota_message", side_effect=lambda v: calls.append("publish")
    )

    result = jetstan_deploy.main(["--package", "agent", "--yes"])

    assert result == 0
    assert calls == ["test", "build", "verify_dist", "verify_identity", "upload", "wait", "publish"]


def test_main_cli_package_never_publishes_an_ota_trigger(tmp_path, mocker) -> None:
    """--package cli has no devices listening for an update - the OTA
    trigger step must never run for it."""
    source_dir = tmp_path / "jetstan-cli"
    source_dir.mkdir()
    (source_dir / "pyproject.toml").write_text('[project]\nname = "jetstan-cli"\nversion = "1.2.3"\n')
    cli_target = PackageTarget(name="jetstan-cli", source_dir=source_dir)
    mocker.patch.dict(jetstan_deploy.PACKAGES, {"cli": cli_target})

    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=cli_target.dist_dir / "x.whl"
    )
    mocker.patch.object(jetstan_deploy, "verify_release_identity")
    mocker.patch.object(jetstan_deploy, "twine_upload")
    wait = mocker.patch.object(jetstan_deploy, "wait_for_propagation")
    publish = mocker.patch.object(jetstan_deploy, "publish_ota_message")

    result = jetstan_deploy.main(["--package", "cli", "--yes"])

    assert result == 0
    wait.assert_not_called()
    publish.assert_not_called()


def test_main_upload_failure_never_reaches_publish(wired, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=wired.dist_dir / "x.whl"
    )
    mocker.patch.object(jetstan_deploy, "verify_release_identity")
    mocker.patch.object(
        jetstan_deploy, "twine_upload", side_effect=jetstan_deploy.DeployError("upload failed")
    )
    publish = mocker.patch.object(jetstan_deploy, "publish_ota_message")

    assert jetstan_deploy.main(["--package", "agent", "--yes"]) == 1
    publish.assert_not_called()
