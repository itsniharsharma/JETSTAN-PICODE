"""Cross-process hand-off for motor speed commands: dashboard -> Arduino.

The FastAPI dashboard (``software/test/server.py``) and the process that
actually owns the Arduino's serial connection (``jetstan_agent``, via
``software/sensors/serial_telemetry.py``) are two different OS
processes - the same constraint ``telemetry_store.py`` documents, just
running in the opposite direction. A browser's speed-slider request
writes a small JSON file here; ``serial_telemetry.py``'s already-running
read loop picks it up and forwards it to the Arduino as a ``CMD:`` line
on the same open connection - one thread keeps sole ownership of the
serial port, so there's never a risk of two processes fighting over the
same file descriptor.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from software.arduino_updates.state_store import atomic_write

logger = logging.getLogger(__name__)

COMMAND_FILENAME = "motor_command.json"
MIN_SPEED_PERCENT = 0
MAX_SPEED_PERCENT = 100


@dataclass(frozen=True)
class MotorCommand:
    timestamp: float
    speed_percent: int


def write_speed_command(state_dir: Path, speed_percent: int) -> MotorCommand:
    """Record a new desired motor speed, for serial_telemetry.py to forward.

    Raises :class:`ValueError` if ``speed_percent`` is out of range -
    the dashboard endpoint turns that into a 4xx response rather than
    silently clamping a value the operator didn't actually ask for.
    """
    if not (MIN_SPEED_PERCENT <= speed_percent <= MAX_SPEED_PERCENT):
        raise ValueError(
            f"speed_percent must be between {MIN_SPEED_PERCENT} and "
            f"{MAX_SPEED_PERCENT}, got {speed_percent}."
        )
    command = MotorCommand(timestamp=time.time(), speed_percent=speed_percent)
    atomic_write(
        state_dir / COMMAND_FILENAME,
        json.dumps({"timestamp": command.timestamp, "speed_percent": command.speed_percent}),
    )
    return command


def clear_pending_command(state_dir: Path) -> None:
    """Remove any pending motor-speed command.

    Called after a genuine firmware flash (see
    ``software/deployment/pipeline.py``'s ``_flash_arduino_task``): a real
    flash resets the Arduino's RAM back to the freshly-compiled firmware's
    own boot-default speed, so a command written before that flash (an
    earlier dashboard session, a manual test) must not be replayed by
    ``serial_telemetry.py``'s next connection onto the new firmware -
    silently overriding its intended default within seconds of it taking
    effect. A no-op if nothing was ever written - same "safe to call
    unconditionally" contract every other state-file helper in this
    project follows.
    """
    (state_dir / COMMAND_FILENAME).unlink(missing_ok=True)


def read_pending_command(state_dir: Path) -> Optional[MotorCommand]:
    """Return the last-written command, or ``None`` if there isn't one yet."""
    path = state_dir / COMMAND_FILENAME
    try:
        payload = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    try:
        return MotorCommand(
            timestamp=float(payload["timestamp"]),
            speed_percent=int(payload["speed_percent"]),
        )
    except (KeyError, TypeError, ValueError):
        logger.warning("Malformed motor command file at %s, ignoring.", path)
        return None
