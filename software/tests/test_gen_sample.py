"""Tests for software.gen_sample.simulator."""

from software.gen_sample.simulator import (
    MAX_CHARGE_CURRENT_A,
    MAX_DISCHARGE_CURRENT_A,
    MAX_PACK_TEMP_C,
    MAX_SPEED_KPH,
    MAX_VOLTAGE_V,
    MIN_PACK_TEMP_C,
    MIN_SPEED_KPH,
    MIN_VOLTAGE_V,
    SensorSimulator,
)


def test_sample_stays_within_plausible_ranges() -> None:
    simulator = SensorSimulator()

    for _ in range(200):
        sample = simulator.sample()

        assert MIN_VOLTAGE_V <= sample.pack_voltage_v <= MAX_VOLTAGE_V
        assert MAX_CHARGE_CURRENT_A <= sample.pack_current_a <= MAX_DISCHARGE_CURRENT_A
        assert MIN_PACK_TEMP_C <= sample.pack_temp_c <= MAX_PACK_TEMP_C
        assert MIN_SPEED_KPH <= sample.speed_kph <= MAX_SPEED_KPH


def test_consecutive_samples_drift_smoothly_not_randomly() -> None:
    simulator = SensorSimulator()
    previous = simulator.sample()

    for _ in range(50):
        current = simulator.sample()
        assert abs(current.speed_kph - previous.speed_kph) <= 8.0 + 0.01
        previous = current


def test_each_sample_has_a_fresh_timestamp() -> None:
    simulator = SensorSimulator()

    first = simulator.sample()
    second = simulator.sample()

    assert second.timestamp >= first.timestamp
