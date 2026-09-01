"""Raw telemetry validation for the SOC module.

Kept separate from sequence-building deliberately: this file only ever
answers "is this a physically sane reading?" - it knows nothing about
the rolling 64-sample window or the model. Unchanged in shape from the
previous SOC implementation - this validation layer's job doesn't depend
on which model architecture consumes its output.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from software.soc.config import SOCConfig
from software.soc.exceptions import InvalidTelemetryError


@dataclass(frozen=True)
class TelemetrySample:
    """One validated raw reading."""

    voltage_v: float
    current_a: float
    temperature_c: float


def validate_telemetry(
    voltage_v: float | None,
    current_a: float | None,
    temperature_c: float | None,
    config: SOCConfig,
) -> TelemetrySample:
    """Validate raw telemetry and return it as a :class:`TelemetrySample`.

    Raises :class:`InvalidTelemetryError` (naming the offending field) if
    a value is missing, not a real number (NaN/inf), or outside the
    configured physically-plausible range.
    """
    voltage_v = _require_finite_number("voltage_v", voltage_v)
    current_a = _require_finite_number("current_a", current_a)
    temperature_c = _require_finite_number("temperature_c", temperature_c)

    _require_in_range("voltage_v", voltage_v, config.min_voltage_v, config.max_voltage_v)
    _require_in_range("current_a", current_a, config.min_current_a, config.max_current_a)
    _require_in_range("temperature_c", temperature_c, config.min_temp_c, config.max_temp_c)

    return TelemetrySample(voltage_v=voltage_v, current_a=current_a, temperature_c=temperature_c)


def _require_finite_number(name: str, value: float | None) -> float:
    if value is None:
        raise InvalidTelemetryError(f"{name} is required but was not provided.")
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidTelemetryError(f"{name} must be a number, got {value!r}.") from exc
    if math.isnan(value):
        raise InvalidTelemetryError(f"{name} is NaN.")
    if math.isinf(value):
        raise InvalidTelemetryError(f"{name} is infinite.")
    return value


def _require_in_range(name: str, value: float, minimum: float, maximum: float) -> None:
    if not (minimum <= value <= maximum):
        raise InvalidTelemetryError(
            f"{name}={value} is outside the plausible range [{minimum}, {maximum}]."
        )
