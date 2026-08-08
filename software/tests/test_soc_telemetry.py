"""Tests for software.soc.telemetry."""

from __future__ import annotations

import math

import pytest

from software.soc.config import SOCConfig
from software.soc.exceptions import InvalidTelemetryError
from software.soc.telemetry import validate_telemetry


def _config(**overrides) -> SOCConfig:
    values = dict(
        model_path=None,
        rolling_window_size=10,
        min_voltage_v=0.0,
        max_voltage_v=1000.0,
        min_current_a=-1000.0,
        max_current_a=1000.0,
        min_temp_c=-40.0,
        max_temp_c=100.0,
        output_scale=1.0,
        output_offset=0.0,
        clamp_enabled=True,
        clamp_min=0.0,
        clamp_max=100.0,
        feature_means=(0.0,) * 8,
        feature_stds=(1.0,) * 8,
    )
    values.update(overrides)
    return SOCConfig(**values)


def test_valid_telemetry_passes_through() -> None:
    sample = validate_telemetry(380.0, 12.5, 28.0, _config())

    assert sample.voltage_v == 380.0
    assert sample.current_a == 12.5
    assert sample.temperature_c == 28.0


def test_negative_current_is_allowed_by_default() -> None:
    sample = validate_telemetry(380.0, -50.0, 28.0, _config())
    assert sample.current_a == -50.0


@pytest.mark.parametrize("field", ["voltage_v", "current_a", "temperature_c"])
def test_missing_field_raises(field: str) -> None:
    values = {"voltage_v": 380.0, "current_a": 12.5, "temperature_c": 28.0}
    values[field] = None

    with pytest.raises(InvalidTelemetryError, match=field):
        validate_telemetry(**values, config=_config())


def test_nan_voltage_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="NaN"):
        validate_telemetry(math.nan, 12.5, 28.0, _config())


def test_inf_current_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="infinite"):
        validate_telemetry(380.0, math.inf, 28.0, _config())


def test_negative_inf_temperature_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="infinite"):
        validate_telemetry(380.0, 12.5, -math.inf, _config())


def test_voltage_above_configured_max_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="voltage_v"):
        validate_telemetry(5000.0, 12.5, 28.0, _config(max_voltage_v=1000.0))


def test_voltage_below_configured_min_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="voltage_v"):
        validate_telemetry(-5.0, 12.5, 28.0, _config(min_voltage_v=0.0))


def test_temperature_out_of_range_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="temperature_c"):
        validate_telemetry(380.0, 12.5, 500.0, _config(max_temp_c=100.0))


def test_non_numeric_value_raises() -> None:
    with pytest.raises(InvalidTelemetryError, match="number"):
        validate_telemetry("not-a-number", 12.5, 28.0, _config())
