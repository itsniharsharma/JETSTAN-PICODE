"""Tests for software.logic.calculations."""

import math

from software.gen_sample.simulator import SensorSample
from software.logic.calculations import (
    BatteryState,
    calculate_rul_cycles,
    calculate_soc,
    calculate_soh,
    determine_drive_mode,
    estimate_range_km,
    estimate_rul_months,
    process_sample,
)


def test_calculate_soc_discharge_reduces_charge() -> None:
    soc = calculate_soc(previous_soc_percent=80.0, current_a=37.5, dt_seconds=3600, capacity_ah=75.0)
    assert soc == 30.0


def test_calculate_soc_charge_increases_charge() -> None:
    soc = calculate_soc(previous_soc_percent=50.0, current_a=-37.5, dt_seconds=3600, capacity_ah=75.0)
    assert soc == 100.0


def test_calculate_soc_clamped_to_0_and_100() -> None:
    assert calculate_soc(5.0, current_a=1000.0, dt_seconds=3600, capacity_ah=75.0) == 0.0
    assert calculate_soc(99.0, current_a=-1000.0, dt_seconds=3600, capacity_ah=75.0) == 100.0


def test_calculate_soh_is_capacity_ratio() -> None:
    assert calculate_soh(measured_capacity_ah=60.0, rated_capacity_ah=75.0) == 80.0


def test_calculate_soh_clamped_to_100() -> None:
    assert calculate_soh(measured_capacity_ah=80.0, rated_capacity_ah=75.0) == 100.0


def test_calculate_rul_cycles_positive_degradation() -> None:
    rul = calculate_rul_cycles(
        soh_percent=90.0, degradation_per_cycle_percent=0.01, end_of_life_soh_percent=80.0
    )
    assert rul == 1000.0


def test_calculate_rul_cycles_at_or_below_end_of_life_is_zero() -> None:
    assert calculate_rul_cycles(80.0, 0.01, end_of_life_soh_percent=80.0) == 0.0
    assert calculate_rul_cycles(70.0, 0.01, end_of_life_soh_percent=80.0) == 0.0


def test_calculate_rul_cycles_zero_degradation_is_infinite() -> None:
    assert calculate_rul_cycles(90.0, 0.0) == math.inf


def test_estimate_range_km_scales_with_soc() -> None:
    assert estimate_range_km(soc_percent=100.0, max_range_km=120.0) == 120.0
    assert estimate_range_km(soc_percent=50.0, max_range_km=120.0) == 60.0


def test_estimate_rul_months_converts_cycles() -> None:
    assert estimate_rul_months(rul_cycles=900.0, cycles_per_month=30.0) == 30.0


def test_estimate_rul_months_infinite_stays_infinite() -> None:
    assert estimate_rul_months(rul_cycles=math.inf) == math.inf


def test_determine_drive_mode_thresholds() -> None:
    assert determine_drive_mode(10.0) == "ECO"
    assert determine_drive_mode(60.0) == "CITY"
    assert determine_drive_mode(100.0) == "SPORT"


def test_process_sample_returns_combined_reading_and_updates_state() -> None:
    state = BatteryState(rated_capacity_ah=75.0, measured_capacity_ah=75.0, soc_percent=80.0)
    sample = SensorSample(
        timestamp=1234.0,
        pack_voltage_v=370.0,
        pack_current_a=75.0,
        pack_temp_c=30.0,
        ambient_temp_c=22.0,
        speed_kph=60.0,
    )

    reading = process_sample(sample, state, dt_seconds=3600)

    assert reading.pack_voltage_v == 370.0
    assert reading.speed_kph == 60.0
    assert reading.soc_percent < 80.0  # discharged
    assert 0.0 <= reading.soh_percent <= 100.0
    assert reading.rul_cycles >= 0.0
    assert state.soc_percent == reading.soc_percent  # state mutated in place
    assert state.cycle_count > 0.0
    assert reading.odometer_km == 60.0  # 60 kph for 1 hour
    assert reading.range_km == estimate_range_km(reading.soc_percent)
    assert reading.drive_mode == "CITY"


def test_low_soc_triggers_charging_instead_of_further_discharge() -> None:
    state = BatteryState(soc_percent=10.0)
    sample = SensorSample(
        timestamp=1234.0,
        pack_voltage_v=370.0,
        pack_current_a=50.0,  # discharging - would normally reduce SoC further
        pack_temp_c=30.0,
        ambient_temp_c=22.0,
        speed_kph=20.0,
    )

    # First tick crosses the threshold and flips the flag; the second tick
    # is where charging actually takes effect.
    process_sample(sample, state, dt_seconds=10)
    assert state.charging is True
    soc_after_first_tick = state.soc_percent

    reading = process_sample(sample, state, dt_seconds=10)

    assert reading.soc_percent > soc_after_first_tick  # charged up, not discharged further


def test_charging_stops_once_fully_charged() -> None:
    state = BatteryState(soc_percent=94.0, charging=True)
    sample = SensorSample(
        timestamp=1234.0,
        pack_voltage_v=380.0,
        pack_current_a=0.0,
        pack_temp_c=25.0,
        ambient_temp_c=22.0,
        speed_kph=0.0,
    )

    process_sample(sample, state, dt_seconds=60)

    assert state.charging is False


def test_battery_never_gets_permanently_stuck_at_zero() -> None:
    state = BatteryState(soc_percent=1.0)
    sample = SensorSample(
        timestamp=1234.0,
        pack_voltage_v=370.0,
        pack_current_a=100.0,
        pack_temp_c=30.0,
        ambient_temp_c=22.0,
        speed_kph=50.0,
    )

    # Simulate a long run - should start charging and recover, not sit at 0.
    for _ in range(1000):
        reading = process_sample(sample, state, dt_seconds=10)

    assert reading.soc_percent > 50.0
