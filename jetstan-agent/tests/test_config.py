"""Tests for jetstan_agent.config."""

import pytest

from jetstan_agent import config as config_module
from jetstan_agent.config import ConfigError, DockerConfig, MQTTConfig


def _set_required_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MQTT_HOST", "broker.hivemq.cloud")
    monkeypatch.setenv("MQTT_USERNAME", "demo-user")
    monkeypatch.setenv("MQTT_PASSWORD", "demo-pass")


def test_from_env_reads_required_and_default_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_credentials(monkeypatch)
    monkeypatch.delenv("MQTT_PORT", raising=False)
    monkeypatch.delenv("MQTT_TOPIC", raising=False)

    config = MQTTConfig.from_env()

    assert config.host == "broker.hivemq.cloud"
    assert config.username == "demo-user"
    assert config.password == "demo-pass"
    assert config.port == 8883
    assert config.topic_update == "jetstan/demo/update"


def test_from_env_raises_when_credentials_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MQTT_HOST", raising=False)
    monkeypatch.delenv("MQTT_USERNAME", raising=False)
    monkeypatch.delenv("MQTT_PASSWORD", raising=False)

    with pytest.raises(ConfigError):
        MQTTConfig.from_env()


def test_read_machine_id_returns_stripped_file_contents(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.read_text.return_value = "abcdef0123456789\n"
    mocker.patch("jetstan_agent.config.Path", return_value=fake_path)

    assert config_module.read_machine_id() == "abcdef0123456789"


def test_read_machine_id_returns_empty_string_when_unreadable(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.read_text.side_effect = OSError("no such file")
    mocker.patch("jetstan_agent.config.Path", return_value=fake_path)

    assert config_module.read_machine_id() == ""


def test_default_client_id_uses_machine_id_when_present(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.read_text.return_value = "abcdef0123456789\n"
    mocker.patch("jetstan_agent.config.Path", return_value=fake_path)

    assert config_module._default_client_id() == "jetstan-abcdef012345"


def test_default_client_id_falls_back_when_no_machine_id(mocker) -> None:
    fake_path = mocker.Mock()
    fake_path.read_text.side_effect = OSError("no such file")
    mocker.patch("jetstan_agent.config.Path", return_value=fake_path)
    mocker.patch("jetstan_agent.config.uuid.getnode", return_value=0x001122334455)

    assert config_module._default_client_id() == "jetstan-001122334455"


def test_from_env_uses_derived_client_id_by_default(
    monkeypatch: pytest.MonkeyPatch, mocker
) -> None:
    """No two devices share a client_id unless explicitly told to - a
    fixed shared default already caused a real broker-disconnect bug
    once (two connections claiming the same client_id)."""
    _set_required_credentials(monkeypatch)
    monkeypatch.delenv("JETSTAN_MQTT_CLIENT_ID", raising=False)
    mocker.patch("jetstan_agent.config._default_client_id", return_value="jetstan-abc123")

    assert MQTTConfig.from_env().client_id == "jetstan-abc123"


def test_from_env_respects_explicit_client_id_override(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_credentials(monkeypatch)
    monkeypatch.setenv("JETSTAN_MQTT_CLIENT_ID", "fleet-vehicle-042")

    assert MQTTConfig.from_env().client_id == "fleet-vehicle-042"


def test_get_update_max_attempts_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JETSTAN_UPDATE_MAX_ATTEMPTS", raising=False)
    assert config_module.get_update_max_attempts() == config_module.DEFAULT_UPDATE_MAX_ATTEMPTS

    monkeypatch.setenv("JETSTAN_UPDATE_MAX_ATTEMPTS", "12")
    assert config_module.get_update_max_attempts() == 12


def test_get_update_retry_delay_seconds_default_and_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JETSTAN_UPDATE_RETRY_DELAY_SECONDS", raising=False)
    assert (
        config_module.get_update_retry_delay_seconds()
        == config_module.DEFAULT_UPDATE_RETRY_DELAY_SECONDS
    )

    monkeypatch.setenv("JETSTAN_UPDATE_RETRY_DELAY_SECONDS", "45")
    assert config_module.get_update_retry_delay_seconds() == 45


def test_docker_config_from_env_reads_all_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_IMAGE", "ghcr.io/itsniharsharma/jetstan-edge")
    monkeypatch.setenv("GHCR_USERNAME", "itsniharsharma")
    monkeypatch.setenv("GHCR_TOKEN", "ghp_fakeTestTokenNeverRealDoNotFlag")

    config = DockerConfig.from_env()

    assert config.image == "ghcr.io/itsniharsharma/jetstan-edge"
    assert config.registry == "ghcr.io"
    assert config.ghcr_username == "itsniharsharma"
    assert config.ghcr_token == "ghp_fakeTestTokenNeverRealDoNotFlag"


def test_docker_config_from_env_raises_when_any_value_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCKER_IMAGE", raising=False)
    monkeypatch.delenv("GHCR_USERNAME", raising=False)
    monkeypatch.delenv("GHCR_TOKEN", raising=False)

    with pytest.raises(ConfigError):
        DockerConfig.from_env()
