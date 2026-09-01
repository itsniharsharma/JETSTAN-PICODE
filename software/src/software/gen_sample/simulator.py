"""Simulates the raw sensor readings needed to compute SoC/SoH/RUL.

A stateless random() call per reading would jump around unrealistically
(voltage/speed don't teleport between values). SensorSimulator instead
keeps the last reading and nudges it by a small random step each call,
clamped to a plausible range - so repeated samples look like a car
actually driving, not noise.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass

NOMINAL_VOLTAGE_V = 380.0
MIN_VOLTAGE_V = 320.0
MAX_VOLTAGE_V = 400.0

MAX_DISCHARGE_CURRENT_A = 150.0
MAX_CHARGE_CURRENT_A = -50.0

MIN_PACK_TEMP_C = 15.0
MAX_PACK_TEMP_C = 45.0

MIN_SPEED_KPH = 0.0
MAX_SPEED_KPH = 120.0


@dataclass(frozen=True)
class SensorSample:
    """One raw reading from the (simulated) battery and drivetrain sensors."""

    timestamp: float
    pack_voltage_v: float
    pack_current_a: float
    pack_temp_c: float
    ambient_temp_c: float
    speed_kph: float


class SensorSimulator:
    """Generates a plausible, smoothly-drifting stream of sensor samples."""

    def __init__(self) -> None:
        self._voltage_v = NOMINAL_VOLTAGE_V
        self._current_a = 0.0
        self._pack_temp_c = 25.0
        self._ambient_temp_c = 22.0
        self._speed_kph = 0.0

    def sample(self) -> SensorSample:
        """Return the next reading, nudged from the previous one."""
        self._speed_kph = _clamp(
            self._speed_kph + random.uniform(-8.0, 8.0), MIN_SPEED_KPH, MAX_SPEED_KPH
        )
        # More speed change implies more current draw (acceleration/regen).
        target_current = (self._speed_kph / MAX_SPEED_KPH) * MAX_DISCHARGE_CURRENT_A
        self._current_a = _clamp(
            self._current_a + (target_current - self._current_a) * 0.3 + random.uniform(-3.0, 3.0),
            MAX_CHARGE_CURRENT_A,
            MAX_DISCHARGE_CURRENT_A,
        )
        # Voltage sags under discharge load, recovers under light/charge current.
        sag = (self._current_a / MAX_DISCHARGE_CURRENT_A) * 15.0
        self._voltage_v = _clamp(
            NOMINAL_VOLTAGE_V - sag + random.uniform(-1.0, 1.0), MIN_VOLTAGE_V, MAX_VOLTAGE_V
        )
        # Pack warms up under load, drifts back toward ambient otherwise.
        heating = max(self._current_a, 0.0) * 0.02
        cooling = (self._pack_temp_c - self._ambient_temp_c) * 0.01
        self._pack_temp_c = _clamp(
            self._pack_temp_c + heating - cooling + random.uniform(-0.2, 0.2),
            MIN_PACK_TEMP_C,
            MAX_PACK_TEMP_C,
        )
        self._ambient_temp_c = _clamp(
            self._ambient_temp_c + random.uniform(-0.1, 0.1), 10.0, 35.0
        )

        return SensorSample(
            timestamp=time.time(),
            pack_voltage_v=round(self._voltage_v, 2),
            pack_current_a=round(self._current_a, 2),
            pack_temp_c=round(self._pack_temp_c, 2),
            ambient_temp_c=round(self._ambient_temp_c, 2),
            speed_kph=round(self._speed_kph, 1),
        )


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))
