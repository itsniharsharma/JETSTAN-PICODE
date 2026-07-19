"""Tests for jetstan_agent.config."""

import pytest

from jetstan_agent.config import ConfigError, MQTTConfig


def test_from_env_reads_required_and_default_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MQTT_HOST", "broker.hivemq.cloud")
    monkeypatch.setenv("MQTT_USERNAME", "demo-user")
    monkeypatch.setenv("MQTT_PASSWORD", "demo-pass")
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
