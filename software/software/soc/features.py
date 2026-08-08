"""Feature engineering: turns one raw :class:`~software.soc.telemetry.TelemetrySample`
into the exact 8-value feature vector ``xgboost_soc.onnx`` was trained on.

``FeatureEngineer`` is stateful by design - ``dv``, ``di``, and the two
rolling means only mean anything relative to *previous* readings, so it
keeps a small amount of history internally (previous voltage/current,
plus a bounded rolling window) and updates it on every call. One
instance is meant to represent one continuous telemetry stream (this
project's single vehicle), the same assumption ``software/logic/calculations.py``'s
``BatteryState`` already makes elsewhere in this repo.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass

from software.soc.telemetry import TelemetrySample

# Order matters: this is exactly the order xgboost_soc.onnx's single
# input tensor expects, column for column.
FEATURE_NAMES: tuple[str, ...] = (
    "voltage_v",
    "current_a",
    "temperature_c",
    "power_w",
    "dv",
    "di",
    "voltage_mean",
    "current_mean",
)


@dataclass(frozen=True)
class FeatureVector:
    """The 8 computed features, both as an ordered list (for the model)
    and as named fields (for logging/debugging)."""

    voltage_v: float
    current_a: float
    temperature_c: float
    power_w: float
    dv: float
    di: float
    voltage_mean: float
    current_mean: float

    def as_list(self) -> list[float]:
        return [
            self.voltage_v,
            self.current_a,
            self.temperature_c,
            self.power_w,
            self.dv,
            self.di,
            self.voltage_mean,
            self.current_mean,
        ]


class FeatureEngineer:
    """Stateful feature computation for one continuous telemetry stream."""

    def __init__(self, rolling_window_size: int) -> None:
        if rolling_window_size < 1:
            raise ValueError(f"rolling_window_size must be >= 1, got {rolling_window_size}.")
        self._rolling_window_size = rolling_window_size
        self._lock = threading.Lock()
        self._previous_voltage: float | None = None
        self._previous_current: float | None = None
        self._voltage_window: deque[float] = deque(maxlen=rolling_window_size)
        self._current_window: deque[float] = deque(maxlen=rolling_window_size)

    def transform(self, sample: TelemetrySample) -> FeatureVector:
        """Compute the full feature vector for ``sample`` and advance state.

        ``dv``/``di`` are computed against the state *before* this call
        (0.0 on the very first sample, since there's nothing to diff
        against yet); the rolling means include this sample.
        """
        with self._lock:
            previous_voltage = self._previous_voltage
            previous_current = self._previous_current

            dv = 0.0 if previous_voltage is None else sample.voltage_v - previous_voltage
            di = 0.0 if previous_current is None else sample.current_a - previous_current

            self._voltage_window.append(sample.voltage_v)
            self._current_window.append(sample.current_a)
            voltage_mean = sum(self._voltage_window) / len(self._voltage_window)
            current_mean = sum(self._current_window) / len(self._current_window)

            self._previous_voltage = sample.voltage_v
            self._previous_current = sample.current_a

        return FeatureVector(
            voltage_v=sample.voltage_v,
            current_a=sample.current_a,
            temperature_c=sample.temperature_c,
            power_w=sample.voltage_v * sample.current_a,
            dv=dv,
            di=di,
            voltage_mean=voltage_mean,
            current_mean=current_mean,
        )

    def reset(self) -> None:
        """Clear all history - starts the stream over from scratch."""
        with self._lock:
            self._previous_voltage = None
            self._previous_current = None
            self._voltage_window.clear()
            self._current_window.clear()
