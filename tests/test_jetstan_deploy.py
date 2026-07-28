"""Tests for scripts.jetstan_deploy.

Every OS-facing call (subprocess, network, MQTT publish) is mocked -
this is a dev-machine tool that talks to real PyPI and a real broker,
neither of which a test should ever touch.
"""

from __future__ import annotations

import subprocess
import urllib.error

import pytest

from scripts import jetstan_deploy


def _completed(returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode)


@pytest.fixture
def rig(tmp_path, mocker):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "jetstan-agent"\nversion = "1.2.3"\n')
    mocker.patch.object(jetstan_deploy, "PYPROJECT_PATH", pyproject)
    mocker.patch.object(jetstan_deploy, "DIST_DIR", tmp_path / "dist")
    mocker.patch.object(jetstan_deploy, "BUILD_DIR", tmp_path / "build")
    mocker.patch.object(jetstan_deploy, "EGG_INFO_DIR", tmp_path / "egg-info")
    return pyproject


def test_read_version_reads_from_pyproject(rig) -> None:
    assert jetstan_deploy.read_version() == "1.2.3"


def test_version_already_published_true_on_200(mocker) -> None:
    response = mocker.MagicMock()
    response.status = 200
    response.__enter__.return_value = response
    mocker.patch("scripts.jetstan_deploy.urllib.request.urlopen", return_value=response)

    assert jetstan_deploy.version_already_published("1.2.3") is True


def test_version_already_published_false_on_404(mocker) -> None:
    mocker.patch(
        "scripts.jetstan_deploy.urllib.request.urlopen",
        side_effect=urllib.error.HTTPError("url", 404, "not found", {}, None),
    )

    assert jetstan_deploy.version_already_published("1.2.3") is False


def test_version_already_published_false_on_network_error(mocker) -> None:
    mocker.patch(
        "scripts.jetstan_deploy.urllib.request.urlopen",
        side_effect=urllib.error.URLError("network down"),
    )

    assert jetstan_deploy.version_already_published("1.2.3") is False


def test_run_tests_raises_on_failure(mocker) -> None:
    mocker.patch("scripts.jetstan_deploy.subprocess.run", return_value=_completed(1))

    with pytest.raises(jetstan_deploy.DeployError):
        jetstan_deploy.run_tests()


def test_run_tests_passes_on_success(mocker) -> None:
    mocker.patch("scripts.jetstan_deploy.subprocess.run", return_value=_completed(0))
    jetstan_deploy.run_tests()  # must not raise


def test_clean_and_build_removes_stale_dirs_and_builds(rig, mocker) -> None:
    jetstan_deploy.DIST_DIR.mkdir(parents=True)
    (jetstan_deploy.DIST_DIR / "stale-0.0.1-py3-none-any.whl").write_bytes(b"stale")
    run = mocker.patch("scripts.jetstan_deploy.subprocess.run", return_value=_completed(0))

    jetstan_deploy.clean_and_build()

    assert not jetstan_deploy.DIST_DIR.exists()
    assert run.call_args.args[0][-2:] == ["-m", "build"] or "build" in run.call_args.args[0]


def test_clean_and_build_raises_on_build_failure(rig, mocker) -> None:
    mocker.patch("scripts.jetstan_deploy.subprocess.run", return_value=_completed(1))

    with pytest.raises(jetstan_deploy.DeployError):
        jetstan_deploy.clean_and_build()


def test_verify_dist_matches_version_raises_when_no_wheel(rig) -> None:
    jetstan_deploy.DIST_DIR.mkdir(parents=True)

    with pytest.raises(jetstan_deploy.DeployError, match="found 0"):
        jetstan_deploy.verify_dist_matches_version("1.2.3")


def test_verify_dist_matches_version_raises_on_stale_extra_wheel(rig) -> None:
    jetstan_deploy.DIST_DIR.mkdir(parents=True)
    (jetstan_deploy.DIST_DIR / "jetstan_agent-1.2.3-py3-none-any.whl").write_bytes(b"x")
    (jetstan_deploy.DIST_DIR / "jetstan_agent-1.2.2-py3-none-any.whl").write_bytes(b"x")

    with pytest.raises(jetstan_deploy.DeployError, match="found 2"):
        jetstan_deploy.verify_dist_matches_version("1.2.3")


def test_verify_dist_matches_version_raises_on_version_mismatch(rig) -> None:
    jetstan_deploy.DIST_DIR.mkdir(parents=True)
    (jetstan_deploy.DIST_DIR / "jetstan_agent-9.9.9-py3-none-any.whl").write_bytes(b"x")

    with pytest.raises(jetstan_deploy.DeployError, match="does not match"):
        jetstan_deploy.verify_dist_matches_version("1.2.3")


def test_verify_dist_matches_version_returns_path_on_success(rig) -> None:
    jetstan_deploy.DIST_DIR.mkdir(parents=True)
    wheel = jetstan_deploy.DIST_DIR / "jetstan_agent-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"x")

    assert jetstan_deploy.verify_dist_matches_version("1.2.3") == wheel


def test_twine_upload_raises_on_failure(mocker, tmp_path) -> None:
    mocker.patch("scripts.jetstan_deploy.subprocess.run", return_value=_completed(1))

    with pytest.raises(jetstan_deploy.DeployError):
        jetstan_deploy.twine_upload(tmp_path / "fake.whl")


def test_publish_ota_message_raises_when_no_mqtt_config(mocker) -> None:
    from jetstan_agent.config import ConfigError

    mocker.patch(
        "jetstan_agent.config.MQTTConfig.from_env", side_effect=ConfigError("no MQTT_HOST")
    )

    with pytest.raises(jetstan_deploy.DeployError, match="OTA trigger"):
        jetstan_deploy.publish_ota_message("1.2.3")


def test_publish_ota_message_publishes_expected_payload(mocker) -> None:
    fake_config = mocker.Mock(
        host="broker.example.com",
        port=8883,
        username="u",
        password="p",
        topic_update="jetstan/demo/update",
    )
    mocker.patch("jetstan_agent.config.MQTTConfig.from_env", return_value=fake_config)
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


def test_main_aborts_when_version_already_published(rig, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=True)
    run_tests = mocker.patch.object(jetstan_deploy, "run_tests")

    assert jetstan_deploy.main([]) == 1
    run_tests.assert_not_called()


def test_main_dry_run_stops_before_upload(rig, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=jetstan_deploy.DIST_DIR
    )
    upload = mocker.patch.object(jetstan_deploy, "twine_upload")
    publish = mocker.patch.object(jetstan_deploy, "publish_ota_message")

    assert jetstan_deploy.main(["--dry-run"]) == 0

    upload.assert_not_called()
    publish.assert_not_called()


def test_main_skip_tests_flag_skips_test_suite(rig, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    run_tests = mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=jetstan_deploy.DIST_DIR
    )

    jetstan_deploy.main(["--dry-run", "--skip-tests"])

    run_tests.assert_not_called()


def test_main_declined_confirmation_aborts_without_uploading(rig, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=jetstan_deploy.DIST_DIR
    )
    mocker.patch("builtins.input", return_value="n")
    upload = mocker.patch.object(jetstan_deploy, "twine_upload")

    assert jetstan_deploy.main([]) == 1
    upload.assert_not_called()


def test_main_happy_path_runs_every_step_in_order(rig, mocker) -> None:
    calls: list[str] = []
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests", side_effect=lambda: calls.append("test"))
    mocker.patch.object(
        jetstan_deploy, "clean_and_build", side_effect=lambda: calls.append("build")
    )
    mocker.patch.object(
        jetstan_deploy,
        "verify_dist_matches_version",
        side_effect=lambda v: (calls.append("verify"), jetstan_deploy.DIST_DIR / "x.whl")[1],
    )
    mocker.patch.object(
        jetstan_deploy, "twine_upload", side_effect=lambda p: calls.append("upload")
    )
    mocker.patch.object(
        jetstan_deploy, "wait_for_propagation", side_effect=lambda s: calls.append("wait")
    )
    mocker.patch.object(
        jetstan_deploy, "publish_ota_message", side_effect=lambda v: calls.append("publish")
    )

    result = jetstan_deploy.main(["--yes"])

    assert result == 0
    assert calls == ["test", "build", "verify", "upload", "wait", "publish"]


def test_main_upload_failure_never_reaches_publish(rig, mocker) -> None:
    mocker.patch.object(jetstan_deploy, "version_already_published", return_value=False)
    mocker.patch.object(jetstan_deploy, "run_tests")
    mocker.patch.object(jetstan_deploy, "clean_and_build")
    mocker.patch.object(
        jetstan_deploy, "verify_dist_matches_version", return_value=jetstan_deploy.DIST_DIR
    )
    mocker.patch.object(
        jetstan_deploy, "twine_upload", side_effect=jetstan_deploy.DeployError("upload failed")
    )
    publish = mocker.patch.object(jetstan_deploy, "publish_ota_message")

    assert jetstan_deploy.main(["--yes"]) == 1
    publish.assert_not_called()
