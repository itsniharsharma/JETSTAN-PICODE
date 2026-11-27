"""MQTT transport layer: TLS connection, subscribe, publish, reconnect.

This module owns everything specific to *talking* to the broker. It knows
nothing about OTA, updates, or business logic — it only delivers raw
messages to whatever callback the caller supplies. That separation keeps
this module reusable once OTA features are added on top of it.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

import paho.mqtt.client as mqtt

from jetstan_agent import sd_notify, updater
from jetstan_agent.config import MQTTConfig

logger = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes], None]

_MIN_RECONNECT_DELAY_SECONDS = 1
_MAX_RECONNECT_DELAY_SECONDS = 120
_WATCHDOG_USEC_ENV = "WATCHDOG_USEC"


class MQTTClient:
    """A TLS-secured MQTT client with automatic reconnection."""

    def __init__(self, config: MQTTConfig, on_message: MessageHandler) -> None:
        """Create the client and wire up callbacks. Does not connect yet."""
        self._config = config
        self._on_message_callback = on_message

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=config.client_id,
        )
        self._client.username_pw_set(config.username, config.password)
        self._client.tls_set()  # verifies the broker cert against system CAs
        self._client.reconnect_delay_set(
            min_delay=_MIN_RECONNECT_DELAY_SECONDS,
            max_delay=_MAX_RECONNECT_DELAY_SECONDS,
        )

        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message

    def run_forever(self) -> None:
        """Connect and block, automatically reconnecting on any drop.

        Uses ``connect_async`` + ``loop_forever(retry_first_connection=True)``
        so that even the *initial* connection attempt is retried with
        backoff if the broker is temporarily unreachable — not just
        reconnects after an established session drops.

        Readiness: a proven version reports READY right away, so an
        offline device (no route to the broker) stays up and keeps
        retrying instead of being killed by systemd's start timeout and
        restarted forever. A version on probation after a self-update
        still reports READY only once connected (see _handle_connect), so
        a release that can't connect keeps failing its start and gets
        rolled back by supervisor.py.
        """
        self._start_watchdog_thread()

        if not updater.update_on_probation():
            sd_notify.notify_ready()
            logger.info("Agent ready; the broker connection is established in the background.")

        logger.info(
            "Connecting to %s:%d as client '%s'...",
            self._config.host,
            self._config.port,
            self._config.client_id,
        )
        self._client.connect_async(
            self._config.host,
            self._config.port,
            keepalive=self._config.keepalive_seconds,
        )
        self._client.loop_forever(retry_first_connection=True)

    def _start_watchdog_thread(self) -> None:
        """Pet the systemd watchdog on a background thread, if enabled.

        systemd sets ``WATCHDOG_USEC`` automatically when the unit has
        ``WatchdogSec=`` configured. Pinging at half that interval keeps a
        comfortable margin. Absent outside systemd (e.g. local dev), so
        this is a no-op there.
        """
        watchdog_usec = os.environ.get(_WATCHDOG_USEC_ENV)
        if not watchdog_usec:
            return

        interval_seconds = int(watchdog_usec) / 1_000_000 / 2

        def _ping_forever() -> None:
            while True:
                sd_notify.notify_watchdog()
                time.sleep(interval_seconds)

        threading.Thread(target=_ping_forever, daemon=True).start()

    def publish(self, topic: str, payload: str, qos: int = 1) -> None:
        """Publish ``payload`` to ``topic``."""
        logger.debug("Publishing to '%s': %s", topic, payload)
        self._client.publish(topic, payload=payload, qos=qos)

    def disconnect(self) -> None:
        """Gracefully close the connection."""
        logger.info("Disconnecting from broker.")
        self._client.disconnect()

    def _handle_connect(
        self,
        client: mqtt.Client,
        userdata: object,
        connect_flags: mqtt.ConnectFlags,
        reason_code: mqtt.ReasonCode,
        properties: mqtt.Properties | None,
    ) -> None:
        if reason_code.is_failure:
            logger.error("Connection failed: %s", reason_code)
            return

        logger.info("Connected to broker.")
        # QoS 1 (at-least-once), not the client default of 0: a dropped
        # ota.available message would otherwise just never arrive, with
        # no retry - broker-guaranteed redelivery costs nothing extra
        # here since apply_update() is already explicitly idempotent
        # against a duplicate/redelivered message (see message_router.py).
        client.subscribe(self._config.topic_update, qos=1)
        logger.info("Subscribed to '%s'.", self._config.topic_update)
        sd_notify.notify_ready()
        # Same "proven alive" moment as the readiness signal above: this
        # boot is no longer a rollback candidate for supervisor.py, even
        # if it were to crash later for an unrelated reason - see
        # updater.mark_update_healthy's docstring.
        updater.mark_update_healthy()

    def _handle_disconnect(
        self,
        client: mqtt.Client,
        userdata: object,
        disconnect_flags: mqtt.DisconnectFlags,
        reason_code: mqtt.ReasonCode,
        properties: mqtt.Properties | None,
    ) -> None:
        if reason_code.is_failure:
            logger.warning("Disconnected unexpectedly (%s). Reconnecting...", reason_code)
        else:
            logger.info("Disconnected.")

    def _handle_message(
        self, client: mqtt.Client, userdata: object, message: mqtt.MQTTMessage
    ) -> None:
        self._on_message_callback(message.topic, message.payload)
