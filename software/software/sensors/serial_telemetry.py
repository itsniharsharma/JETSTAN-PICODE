"""Reads live voltage/temperature telemetry from the Arduino over USB
serial and publishes it to the shared state file
``software.sensors.telemetry_store`` reads back - and, in the other
direction, forwards pending motor speed commands
(``software.sensors.motor_control``) from the dashboard to the Arduino
on the same connection.

Started by ``software/deployment/pipeline.py``'s ``start_serial_telemetry``
task, only after ``flash_arduino_firmware`` has completed - avrdude needs
exclusive access to the port while flashing, so this must never hold it
open before that's done.

One thread owns the connection for both directions deliberately: pyserial
isn't guaranteed safe for concurrent access from multiple threads, and a
single owner also means there's exactly one place that can ever write to
the Arduino, never two racing to send different commands.

Deliberately never raises out of the background thread it starts: a
disconnected sensor, a bad line, or a missing ``pyserial`` install must
degrade to "no real reading available" (the dashboard falls back to
simulated values - see ``software/test/server.py``), never take the
agent down.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from software.arduino_updates.state_store import atomic_write
from software.sensors.motor_control import read_pending_command

try:
    import serial  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - installed by the DAG's dependency task
    serial = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

TELEMETRY_FILENAME = "latest_telemetry.json"
_TELEMETRY_PREFIX = "TLM:"
_COMMAND_PREFIX = "CMD:"
_RECONNECT_DELAY_SECONDS = 5.0
_READ_TIMEOUT_SECONDS = 2.0


def start_serial_telemetry(port: str, baud: int, state_dir: Path) -> None:
    """Start the background thread that reads the Arduino and publishes
    readings under ``state_dir``. Fire-and-forget: returns immediately.

    No-ops (logs and returns) if ``pyserial`` isn't importable - callers
    are expected to run ``dependencies.ensure_pyserial_installed()``
    first (see the ``install_python_dependencies`` DAG task), but a
    missing library here must degrade gracefully, not crash startup.
    """
    if serial is None:
        logger.error(
            "pyserial is not installed; real sensor telemetry unavailable "
            "(the install_python_dependencies DAG task should have installed "
            "it - check its logs)."
        )
        return

    thread = threading.Thread(
        target=_run_forever, args=(port, baud, state_dir), daemon=True
    )
    thread.start()
    logger.info("Serial telemetry reader started on %s @ %d baud", port, baud)


def _run_forever(port: str, baud: int, state_dir: Path) -> None:
    while True:
        try:
            _read_and_publish_forever(port, baud, state_dir)
        except Exception:  # noqa: BLE001 - a disconnect/bad line must never kill this loop
            logger.exception(
                "Serial telemetry read failed; reconnecting in %ss.",
                _RECONNECT_DELAY_SECONDS,
            )
        time.sleep(_RECONNECT_DELAY_SECONDS)


def _read_and_publish_forever(port: str, baud: int, state_dir: Path) -> None:
    target_path = state_dir / TELEMETRY_FILENAME
    last_forwarded_command_at = 0.0
    with serial.Serial(port, baud, timeout=_READ_TIMEOUT_SECONDS) as connection:
        while True:
            raw_line = connection.readline()
            if raw_line:
                reading = _parse_line(raw_line)
                if reading is not None:
                    atomic_write(target_path, json.dumps(reading))

            # Checked every loop iteration (at most every _READ_TIMEOUT_SECONDS,
            # since readline() above blocks up to that long when the Arduino's
            # quiet) - responsive enough for a speed slider without a second
            # thread contending for the same connection.
            last_forwarded_command_at = _forward_pending_motor_command(
                connection, state_dir, last_forwarded_command_at
            )


def _forward_pending_motor_command(
    connection: "serial.Serial", state_dir: Path, last_forwarded_command_at: float
) -> float:
    command = read_pending_command(state_dir)
    if command is None or command.timestamp <= last_forwarded_command_at:
        return last_forwarded_command_at

    line = f'{_COMMAND_PREFIX}{{"speed":{command.speed_percent}}}\n'
    connection.write(line.encode("ascii"))
    logger.info("Forwarded motor speed command: %d%%", command.speed_percent)
    return command.timestamp


def _parse_line(raw_line: bytes) -> dict | None:
    try:
        text = raw_line.decode("utf-8", errors="ignore").strip()
    except Exception:  # noqa: BLE001
        return None
    if not text.startswith(_TELEMETRY_PREFIX):
        return None  # boot banner / unrelated noise on the line, not a telemetry frame
    try:
        payload = json.loads(text[len(_TELEMETRY_PREFIX):])
        return {
            "timestamp": time.time(),
            "pack_voltage_v": float(payload["v"]),
            "pack_temp_c": float(payload["t"]),
        }
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        logger.warning("Malformed telemetry line, ignoring: %r", text)
        return None
