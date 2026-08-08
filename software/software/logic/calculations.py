"""SoC/SoH/RUL calculations from raw sensor samples.

Simplified placeholder models:
- SoC: Coulomb counting (integrate current draw against pack capacity).
- SoH: ratio of measured-vs-rated capacity, as a percentage.
- RUL: cycles remaining before SoH degrades to the end-of-life threshold,
  assuming a constant per-cycle degradation rate.
"""

from __future__ import annotations

from dataclasses import dataclass

from software.gen_sample.simulator import SensorSample

DEFAULT_END_OF_LIFE_SOH_PERCENT = 80.0
SECONDS_PER_HOUR = 3600.0

MAX_RANGE_KM = 120.0
CYCLES_PER_MONTH = 30.0

ECO_MODE_MAX_KPH = 40.0
CITY_MODE_MAX_KPH = 80.0

# The simulator only ever produces discharge current, so without a charge
# cycle a long-running demo would drain to 0% and stay there forever.
# Plugging in once SoC gets low, and unplugging once it's full again, keeps
# it behaving like a real vehicle instead of a one-way battery drain.
LOW_SOC_THRESHOLD_PERCENT = 15.0
FULLY_CHARGED_SOC_PERCENT = 95.0
CHARGE_RATE_PERCENT_PER_SECOND = 0.15


@dataclass
class BatteryState:
    """Running battery state, updated as each new sample arrives."""

    rated_capacity_ah: float = 75.0
    measured_capacity_ah: float = 75.0
    soc_percent: float = 80.0
    cycle_count: float = 0.0
    degradation_per_cycle_percent: float = 0.01
    odometer_km: float = 0.0
    charging: bool = False


@dataclass(frozen=True)
class ProcessedReading:
    """A sensor sample plus its computed SoC/SoH/RUL and dashboard-ready fields."""

    timestamp: float
    pack_voltage_v: float
    pack_current_a: float
    pack_temp_c: float
    ambient_temp_c: float
    speed_kph: float
    soc_percent: float
    soh_percent: float
    rul_cycles: float
    cycle_count: float
    range_km: float
    odometer_km: float
    rul_months: float
    drive_mode: str


def calculate_soc(
    previous_soc_percent: float, current_a: float, dt_seconds: float, capacity_ah: float
) -> float:
    """Coulomb counting: positive current_a is discharge, reduces SoC."""
    charge_delta_ah = (current_a * dt_seconds) / SECONDS_PER_HOUR
    soc = previous_soc_percent - (charge_delta_ah / capacity_ah) * 100.0
    return max(0.0, min(100.0, soc))


def calculate_soh(measured_capacity_ah: float, rated_capacity_ah: float) -> float:
    """Ratio of remaining capacity to original rated capacity, as a percentage."""
    soh = (measured_capacity_ah / rated_capacity_ah) * 100.0
    return max(0.0, min(100.0, soh))


def calculate_rul_cycles(
    soh_percent: float,
    degradation_per_cycle_percent: float,
    end_of_life_soh_percent: float = DEFAULT_END_OF_LIFE_SOH_PERCENT,
) -> float:
    """Estimated cycles remaining before SoH reaches the end-of-life threshold."""
    if degradation_per_cycle_percent <= 0:
        return float("inf")

    remaining_soh = soh_percent - end_of_life_soh_percent
    return max(0.0, remaining_soh / degradation_per_cycle_percent)


def estimate_range_km(soc_percent: float, max_range_km: float = MAX_RANGE_KM) -> float:
    """Remaining range, assumed proportional to SoC."""
    return (soc_percent / 100.0) * max_range_km


def estimate_rul_months(rul_cycles: float, cycles_per_month: float = CYCLES_PER_MONTH) -> float:
    """Convert a cycles-remaining estimate into a rough months-remaining estimate."""
    if rul_cycles == float("inf"):
        return float("inf")
    return rul_cycles / cycles_per_month


def determine_drive_mode(speed_kph: float) -> str:
    """A cosmetic mode label derived from current speed - no logic depends on this."""
    if speed_kph <= ECO_MODE_MAX_KPH:
        return "ECO"
    if speed_kph <= CITY_MODE_MAX_KPH:
        return "CITY"
    return "SPORT"


def process_sample(
    sample: SensorSample, state: BatteryState, dt_seconds: float
) -> ProcessedReading:
    """Update ``state`` in place from ``sample`` and return the combined reading."""
    if state.charging:
        state.soc_percent = min(100.0, state.soc_percent + CHARGE_RATE_PERCENT_PER_SECOND * dt_seconds)
    else:
        state.soc_percent = calculate_soc(
            state.soc_percent, sample.pack_current_a, dt_seconds, state.rated_capacity_ah
        )

    if state.soc_percent <= LOW_SOC_THRESHOLD_PERCENT:
        state.charging = True
    elif state.soc_percent >= FULLY_CHARGED_SOC_PERCENT:
        state.charging = False

    charge_delta_ah = abs(sample.pack_current_a * dt_seconds) / SECONDS_PER_HOUR
    state.cycle_count += charge_delta_ah / (2 * state.rated_capacity_ah)
    state.measured_capacity_ah = state.rated_capacity_ah * (
        1 - (state.cycle_count * state.degradation_per_cycle_percent / 100.0)
    )
    state.odometer_km += sample.speed_kph * (dt_seconds / SECONDS_PER_HOUR)

    soh_percent = calculate_soh(state.measured_capacity_ah, state.rated_capacity_ah)
    rul_cycles = calculate_rul_cycles(soh_percent, state.degradation_per_cycle_percent)

    return ProcessedReading(
        timestamp=sample.timestamp,
        pack_voltage_v=sample.pack_voltage_v,
        pack_current_a=sample.pack_current_a,
        pack_temp_c=sample.pack_temp_c,
        ambient_temp_c=sample.ambient_temp_c,
        speed_kph=sample.speed_kph,
        soc_percent=round(state.soc_percent, 2),
        soh_percent=round(soh_percent, 3),
        rul_cycles=round(rul_cycles, 1),
        cycle_count=round(state.cycle_count, 4),
        range_km=round(estimate_range_km(state.soc_percent), 1),
        odometer_km=round(state.odometer_km, 2),
        rul_months=round(estimate_rul_months(rul_cycles), 1),
        drive_mode=determine_drive_mode(sample.speed_kph),
    )
