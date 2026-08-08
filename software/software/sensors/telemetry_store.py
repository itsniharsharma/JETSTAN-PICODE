"""Reads the latest real sensor reading published by
``software.sensors.serial_telemetry``, from the shared state file.

Kept separate from ``serial_telemetry.py`` deliberately: this side has
no ``pyserial`` dependency at all, so ``software/test/server.py`` (which
runs as a separate process from ``jetstan_agent``, and may run with no
Arduino attached at all during local development) never needs it
installed just to fall back to simulated values.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from software.sensors.serial_telemetry import TELEMETRY_FILENAME

logger = logging.getLogger(__name__)

# Matches the dashboard's own STALE_AFTER_MS in frontend/index.html: a
# reading older than this means the writer side (jetstan_agent) has
# stopped publishing - Arduino unplugged, agent restarting, etc. - and
# is treated the same as "no real reading available" rather than shown
# as if it were still live.
STALE_AFTER_SECONDS = 5.0


@dataclass(frozen=True)
class RealSensorReading:
    timestamp: float
    pack_voltage_v: float
    pack_temp_c: float


def read_latest_telemetry(state_dir: Path) -> Optional[RealSensorReading]:
    """Return the latest real reading, or ``None`` if unavailable or stale.

    "Unavailable" covers several distinct causes - telemetry never
    started, the Arduino's not connected, or ``state_dir`` isn't shared
    with whatever process is writing it (e.g. local dev with no hardware
    at all) - all collapsed into the same return value, since the
    caller's fallback (simulated values) is identical regardless of
    which one is actually true.
    """
    path = state_dir / TELEMETRY_FILENAME
    try:
        payload = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None

    try:
        reading = RealSensorReading(
            timestamp=float(payload["timestamp"]),
            pack_voltage_v=float(payload["pack_voltage_v"]),
            pack_temp_c=float(payload["pack_temp_c"]),
        )
    except (KeyError, TypeError, ValueError):
        logger.warning("Malformed telemetry state file at %s, ignoring.", path)
        return None

    if time.time() - reading.timestamp > STALE_AFTER_SECONDS:
        return None
    return reading
