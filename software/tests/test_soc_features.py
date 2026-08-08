"""Tests for software.soc.features."""

from __future__ import annotations

import pytest

from software.soc.features import FEATURE_NAMES, FeatureEngineer
from software.soc.telemetry import TelemetrySample


def test_feature_names_match_model_order() -> None:
    assert FEATURE_NAMES == (
        "voltage_v",
        "current_a",
        "temperature_c",
        "power_w",
        "dv",
        "di",
        "voltage_mean",
        "current_mean",
    )


def test_power_is_voltage_times_current() -> None:
    engineer = FeatureEngineer(rolling_window_size=10)

    features = engineer.transform(TelemetrySample(voltage_v=380.0, current_a=12.5, temperature_c=28.0))

    assert features.power_w == pytest.approx(4750.0)


def test_first_sample_has_zero_dv_di_and_mean_equals_itself() -> None:
    engineer = FeatureEngineer(rolling_window_size=10)

    features = engineer.transform(TelemetrySample(voltage_v=380.0, current_a=12.5, temperature_c=28.0))

    assert features.dv == 0.0
    assert features.di == 0.0
    assert features.voltage_mean == 380.0
    assert features.current_mean == 12.5


def test_second_sample_computes_dv_di_against_first() -> None:
    engineer = FeatureEngineer(rolling_window_size=10)
    engineer.transform(TelemetrySample(voltage_v=380.0, current_a=12.5, temperature_c=28.0))

    features = engineer.transform(TelemetrySample(voltage_v=375.0, current_a=15.0, temperature_c=28.5))

    assert features.dv == pytest.approx(-5.0)
    assert features.di == pytest.approx(2.5)


def test_rolling_mean_averages_within_window() -> None:
    engineer = FeatureEngineer(rolling_window_size=3)
    engineer.transform(TelemetrySample(voltage_v=100.0, current_a=10.0, temperature_c=25.0))
    engineer.transform(TelemetrySample(voltage_v=200.0, current_a=20.0, temperature_c=25.0))

    features = engineer.transform(TelemetrySample(voltage_v=300.0, current_a=30.0, temperature_c=25.0))

    assert features.voltage_mean == pytest.approx(200.0)  # (100+200+300)/3
    assert features.current_mean == pytest.approx(20.0)


def test_rolling_mean_drops_oldest_sample_once_window_full() -> None:
    engineer = FeatureEngineer(rolling_window_size=2)
    engineer.transform(TelemetrySample(voltage_v=100.0, current_a=10.0, temperature_c=25.0))
    engineer.transform(TelemetrySample(voltage_v=200.0, current_a=20.0, temperature_c=25.0))

    features = engineer.transform(TelemetrySample(voltage_v=300.0, current_a=30.0, temperature_c=25.0))

    # Window size 2: only the last two samples (200, 300) contribute.
    assert features.voltage_mean == pytest.approx(250.0)
    assert features.current_mean == pytest.approx(25.0)


def test_as_list_matches_feature_order() -> None:
    engineer = FeatureEngineer(rolling_window_size=10)
    features = engineer.transform(TelemetrySample(voltage_v=380.0, current_a=12.5, temperature_c=28.0))

    assert features.as_list() == [380.0, 12.5, 28.0, 4750.0, 0.0, 0.0, 380.0, 12.5]


def test_reset_clears_history() -> None:
    engineer = FeatureEngineer(rolling_window_size=10)
    engineer.transform(TelemetrySample(voltage_v=380.0, current_a=12.5, temperature_c=28.0))

    engineer.reset()
    features = engineer.transform(TelemetrySample(voltage_v=100.0, current_a=5.0, temperature_c=20.0))

    assert features.dv == 0.0
    assert features.di == 0.0
    assert features.voltage_mean == 100.0


def test_invalid_rolling_window_size_raises() -> None:
    with pytest.raises(ValueError):
        FeatureEngineer(rolling_window_size=0)
