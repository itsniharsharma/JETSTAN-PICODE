"""Unit tests for software.logic.calculations - pure formulas, no
hardware, no I/O. Was previously untested (flagged as a gap in
docs/architecture/testing-strategy.md); this fills it.
"""

from __future__ import annotations

import pytest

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


def test_calculate_soc_discharge_reduces_percent() -> None:
    # 75A for 36s (0.01h) against a 75Ah pack = 0.75Ah drawn = 1% of capacity.
    soc = calculate_soc(80.0, current_a=75.0, dt_seconds=36.0, capacity_ah=75.0)
    assert soc == pytest.approx(79.0)


def test_calculate_soc_charge_increases_percent() -> None:
    soc = calculate_soc(50.0, current_a=-75.0, dt_seconds=3600.0, capacity_ah=75.0)
    assert soc > 50.0


def test_calculate_soc_clamps_to_0_100() -> None:
    assert calculate_soc(2.0, current_a=1000.0, dt_seconds=3600.0, capacity_ah=75.0) == 0.0
    assert calculate_soc(99.0, current_a=-1000.0, dt_seconds=3600.0, capacity_ah=75.0) == 100.0


def test_calculate_soh_is_the_capacity_ratio() -> None:
    assert calculate_soh(measured_capacity_ah=60.0, rated_capacity_ah=75.0) == pytest.approx(80.0)


def test_calculate_soh_clamps_to_0_100() -> None:
    assert calculate_soh(measured_capacity_ah=100.0, rated_capacity_ah=75.0) == 100.0
    assert calculate_soh(measured_capacity_ah=-5.0, rated_capacity_ah=75.0) == 0.0


def test_calculate_rul_cycles_counts_down_to_end_of_life() -> None:
    rul = calculate_rul_cycles(soh_percent=90.0, degradation_per_cycle_percent=0.5, end_of_life_soh_percent=80.0)
    assert rul == pytest.approx(20.0)  # (90-80)/0.5


def test_calculate_rul_cycles_is_infinite_with_no_degradation() -> None:
    assert calculate_rul_cycles(soh_percent=90.0, degradation_per_cycle_percent=0.0) == float("inf")


def test_estimate_range_km_is_proportional_to_soc() -> None:
    assert estimate_range_km(50.0, max_range_km=120.0) == 60.0
    assert estimate_range_km(0.0, max_range_km=120.0) == 0.0
    assert estimate_range_km(100.0, max_range_km=120.0) == 120.0


def test_estimate_rul_months_divides_by_cycles_per_month() -> None:
    assert estimate_rul_months(60.0, cycles_per_month=30.0) == 2.0


def test_estimate_rul_months_passes_through_infinity() -> None:
    assert estimate_rul_months(float("inf")) == float("inf")


@pytest.mark.parametrize(
    "speed_kph,expected_mode", [(0.0, "ECO"), (40.0, "ECO"), (41.0, "CITY"), (80.0, "CITY"), (81.0, "SPORT")]
)
def test_determine_drive_mode_thresholds(speed_kph: float, expected_mode: str) -> None:
    assert determine_drive_mode(speed_kph) == expected_mode


def _sample(**overrides) -> SensorSample:
    defaults = dict(
        timestamp=0.0, pack_voltage_v=380.0, pack_current_a=50.0,
        pack_temp_c=25.0, ambient_temp_c=22.0, speed_kph=40.0,
    )
    defaults.update(overrides)
    return SensorSample(**defaults)


def test_process_sample_discharge_reduces_soc_and_advances_odometer() -> None:
    state = BatteryState(soc_percent=80.0)
    reading = process_sample(_sample(pack_current_a=50.0, speed_kph=60.0), state, dt_seconds=10.0)

    assert reading.soc_percent < 80.0
    assert reading.odometer_km > 0.0
    # state is mutated in place; reading.soc_percent is state.soc_percent rounded to 2dp for display.
    assert round(state.soc_percent, 2) == reading.soc_percent


def test_process_sample_auto_charges_below_the_low_soc_threshold() -> None:
    """BatteryState.charging flips on automatically once SOC drops low
    enough - the "plug in once SoC gets low" behavior process_sample's
    own module docstring describes, so a long-running demo doesn't drain
    to 0% and stay there."""
    state = BatteryState(soc_percent=16.0, charging=False)

    process_sample(_sample(pack_current_a=50.0), state, dt_seconds=100.0)  # drops below 15%
    assert state.charging is True

    reading = process_sample(_sample(pack_current_a=50.0), state, dt_seconds=1.0)
    assert reading.soc_percent > 0.0  # charging, not still draining despite positive current_a


def test_process_sample_stops_charging_once_full() -> None:
    state = BatteryState(soc_percent=94.9, charging=True)

    reading = process_sample(_sample(), state, dt_seconds=10.0)

    assert reading.soc_percent >= 95.0
    assert state.charging is False


def test_process_sample_soh_degrades_as_cycle_count_advances() -> None:
    state = BatteryState(soc_percent=80.0, degradation_per_cycle_percent=1.0)
    first = process_sample(_sample(pack_current_a=75.0), state, dt_seconds=3600.0)

    for _ in range(50):
        process_sample(_sample(pack_current_a=75.0), state, dt_seconds=3600.0)
    last = process_sample(_sample(pack_current_a=75.0), state, dt_seconds=3600.0)

    assert last.soh_percent < first.soh_percent
    assert last.cycle_count > first.cycle_count
