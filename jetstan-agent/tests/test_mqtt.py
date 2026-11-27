"""Tests for jetstan_agent.mqtt.

The real paho client is never connected here — these tests only verify
that MQTTClient configures it correctly and routes messages to the
caller-supplied handler.
"""

from unittest.mock import MagicMock

from jetstan_agent.config import MQTTConfig
from jetstan_agent.mqtt import MQTTClient

_CONFIG = MQTTConfig(
    host="broker.hivemq.cloud",
    port=8883,
    username="demo-user",
    password="demo-pass",
    client_id="jetstan-agent-test",
    keepalive_seconds=60,
    topic_update="jetstan/demo/update",
)


def _build_client(mocker) -> tuple[MQTTClient, MagicMock]:
    mock_paho_client = MagicMock()
    mocker.patch("jetstan_agent.mqtt.mqtt.Client", return_value=mock_paho_client)

    on_message = MagicMock()
    client = MQTTClient(config=_CONFIG, on_message=on_message)
    return client, mock_paho_client


def test_init_configures_tls_and_credentials(mocker) -> None:
    client, mock_paho_client = _build_client(mocker)

    mock_paho_client.username_pw_set.assert_called_once_with("demo-user", "demo-pass")
    mock_paho_client.tls_set.assert_called_once()
    assert client is not None


def test_run_forever_connects_and_loops(mocker, monkeypatch) -> None:
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    client, mock_paho_client = _build_client(mocker)

    client.run_forever()

    mock_paho_client.connect_async.assert_called_once_with(
        "broker.hivemq.cloud", 8883, keepalive=60
    )
    mock_paho_client.loop_forever.assert_called_once_with(retry_first_connection=True)


def test_run_forever_skips_watchdog_thread_when_not_under_systemd(mocker, monkeypatch) -> None:
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    client, _ = _build_client(mocker)
    thread_cls = mocker.patch("jetstan_agent.mqtt.threading.Thread")

    client.run_forever()

    thread_cls.assert_not_called()


def test_run_forever_starts_watchdog_thread_when_under_systemd(mocker, monkeypatch) -> None:
    monkeypatch.setenv("WATCHDOG_USEC", "30000000")
    client, _ = _build_client(mocker)
    thread_cls = mocker.patch("jetstan_agent.mqtt.threading.Thread")

    client.run_forever()

    thread_cls.assert_called_once()
    assert thread_cls.call_args.kwargs["daemon"] is True
    thread_cls.return_value.start.assert_called_once()


def test_handle_connect_subscribes_to_update_topic_at_qos_1(mocker) -> None:
    """QoS 1 (at-least-once), not the client's own default of 0 - a
    dropped ota.available message must be redelivered by the broker, not
    simply lost. Safe because apply_update() is already explicitly
    idempotent against a duplicate/redelivered message."""
    client, mock_paho_client = _build_client(mocker)
    reason_code = MagicMock(is_failure=False)
    notify_ready = mocker.patch("jetstan_agent.mqtt.sd_notify.notify_ready")

    client._handle_connect(mock_paho_client, None, MagicMock(), reason_code, None)

    mock_paho_client.subscribe.assert_called_once_with("jetstan/demo/update", qos=1)
    notify_ready.assert_called_once()


def test_handle_connect_marks_update_healthy_on_success(mocker) -> None:
    """The same 'proven alive' moment as notify_ready - this boot is no
    longer a rollback candidate for supervisor.py once this fires."""
    client, mock_paho_client = _build_client(mocker)
    reason_code = MagicMock(is_failure=False)
    mocker.patch("jetstan_agent.mqtt.sd_notify.notify_ready")
    mark_healthy = mocker.patch("jetstan_agent.mqtt.updater.mark_update_healthy")

    client._handle_connect(mock_paho_client, None, MagicMock(), reason_code, None)

    mark_healthy.assert_called_once()


def test_handle_connect_does_not_notify_ready_on_failure(mocker) -> None:
    client, mock_paho_client = _build_client(mocker)
    reason_code = MagicMock(is_failure=True)
    notify_ready = mocker.patch("jetstan_agent.mqtt.sd_notify.notify_ready")

    client._handle_connect(mock_paho_client, None, MagicMock(), reason_code, None)

    notify_ready.assert_not_called()


def test_handle_connect_does_not_mark_healthy_on_failure(mocker) -> None:
    client, mock_paho_client = _build_client(mocker)
    reason_code = MagicMock(is_failure=True)
    mocker.patch("jetstan_agent.mqtt.sd_notify.notify_ready")
    mark_healthy = mocker.patch("jetstan_agent.mqtt.updater.mark_update_healthy")

    client._handle_connect(mock_paho_client, None, MagicMock(), reason_code, None)

    mark_healthy.assert_not_called()


def test_handle_message_forwards_topic_and_payload(mocker) -> None:
    on_message = MagicMock()
    mock_paho_client = MagicMock()
    mocker.patch("jetstan_agent.mqtt.mqtt.Client", return_value=mock_paho_client)
    client = MQTTClient(config=_CONFIG, on_message=on_message)

    message = MagicMock(topic="jetstan/demo/update", payload=b"hello")
    client._handle_message(mock_paho_client, None, message)

    on_message.assert_called_once_with("jetstan/demo/update", b"hello")


def test_proven_version_reports_ready_before_the_broker_is_reached(mocker, monkeypatch) -> None:
    """Offline is a normal state for a vehicle: a proven version must not
    depend on reaching the broker to count as started, or systemd kills
    and restarts it every TimeoutStartSec while there's no network."""
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    mocker.patch("jetstan_agent.mqtt.updater.update_on_probation", return_value=False)
    notify_ready = mocker.patch("jetstan_agent.mqtt.sd_notify.notify_ready")
    client, mock_paho_client = _build_client(mocker)

    client.run_forever()

    notify_ready.assert_called_once()
    mock_paho_client.loop_forever.assert_called_once()


def test_version_on_probation_reports_ready_only_after_connecting(mocker, monkeypatch) -> None:
    """A just-installed version must still prove it can reach the broker
    before reporting READY, so a broken release fails its start and
    supervisor.py rolls it back."""
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    mocker.patch("jetstan_agent.mqtt.updater.update_on_probation", return_value=True)
    notify_ready = mocker.patch("jetstan_agent.mqtt.sd_notify.notify_ready")
    client, _ = _build_client(mocker)

    client.run_forever()

    notify_ready.assert_not_called()
