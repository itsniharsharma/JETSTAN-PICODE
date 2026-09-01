"""A deterministic, stateful physical-world model of the vehicle - NOT a
second implementation of Jetstan's business logic.

This module only simulates what real hardware would produce: battery
voltage/current/temperature evolving under load or charge, and a coarse
notion of capacity fade over cycles. It does NOT compute SOC or SOH
itself - those numbers only ever come from the REAL runtime
(``software.logic.calculations``, ``software.soc``, ``software.soh``)
consuming this module's output, exactly the way real sensor hardware
feeds the real runtime. See ``docs/architecture/virtual-vehicle.md`` for
the full picture and ``tests/system/test_sil_soc.py`` for the proof that
the real SOC pipeline responds correctly to this simulator's output.

Deliberately simple physics (a single lumped pack model, not per-cell
electrochemistry) - the brief this was built against explicitly says
"does NOT need automotive-grade physical accuracy yet... must instead be
deterministic, configurable, repeatable, stateful, testable."
``random.Random(seed)`` (never the global ``random`` module) is used for
the small amount of measurement noise, so a given seed reproduces byte-
identical output every run.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from enum import Enum


class DriveMode(str, Enum):
    IDLE = "idle"
    NORMAL_DRIVE = "normal_drive"
    ACCELERATION = "acceleration"
    REGEN_BRAKING = "regenerative_braking"
    CHARGING = "charging"
    FAST_CHARGING = "fast_charging"


# Physical constants for the modeled pack - a generic ~75Ah automotive
# pack (matches software.logic.calculations.BatteryState's own default
# rated_capacity_ah=75.0, so a SIL test's numbers are directly comparable
# to that module's existing assumptions).
NOMINAL_VOLTAGE_V = 380.0
MIN_VOLTAGE_V = 300.0
MAX_VOLTAGE_V = 420.0
RATED_CAPACITY_AH = 75.0

# Target current per mode (positive = discharge, negative = charge) - a
# lumped approximation, not a per-cell/per-driveline model.
_MODE_TARGET_CURRENT_A = {
    DriveMode.IDLE: 0.0,
    DriveMode.NORMAL_DRIVE: 40.0,
    DriveMode.ACCELERATION: 120.0,
    DriveMode.REGEN_BRAKING: -30.0,
    DriveMode.CHARGING: -20.0,
    DriveMode.FAST_CHARGING: -80.0,
}

AMBIENT_TEMP_C = 22.0
MIN_TEMP_C = -20.0
MAX_TEMP_C = 80.0

# Capacity fade / internal resistance growth per full-equivalent cycle -
# same order of magnitude as software.logic.calculations.BatteryState's
# own default degradation_per_cycle_percent=0.01, deliberately: a SIL
# test comparing this simulator's SOH trend against the real
# calculate_soh() should see a consistent story, not two unrelated rates.
_CAPACITY_FADE_PER_CYCLE_AH = 0.0075  # ~0.01% of RATED_CAPACITY_AH per cycle
_IR_GROWTH_PER_CYCLE_OHM = 0.00006
_INITIAL_IR_OHM = 0.05


@dataclass
class Cell:
    """One cell's voltage - the pack voltage is len(cells) * a representative cell voltage.

    Not individually balanced/modeled in detail - present so the pack
    has *some* per-cell structure to report (matching the brief's own
    "Battery Pack: cells, voltage, ..." breakdown) without pretending to
    a battery-management-system-grade cell model this project doesn't
    have real hardware for anyway (see arduino firmware: it reads ONE
    pack voltage sensor, not per-cell taps).
    """

    voltage_v: float


@dataclass
class BatteryPack:
    """Authoritative physical state - everything else in this module is
    derived from this each tick."""

    rated_capacity_ah: float = RATED_CAPACITY_AH
    usable_capacity_ah: float = RATED_CAPACITY_AH  # fades with cycling; this IS "true" SOH, not a guess
    # The pack's resting/baseline voltage - what a real OCV-vs-SOC curve
    # would give you if this model tracked SOC internally (it
    # deliberately doesn't - SOC is the real runtime's job, not this
    # simulator's). Load-induced sag/recovery below is layered ON TOP of
    # this, never replaces it - a low value here is how a scenario
    # represents "this pack is already low," since sag alone always
    # relaxes back toward nominal once current settles and can't
    # represent a persistently-depleted pack by itself.
    open_circuit_voltage_v: float = NOMINAL_VOLTAGE_V
    pack_voltage_v: float = NOMINAL_VOLTAGE_V
    pack_current_a: float = 0.0
    pack_temp_c: float = AMBIENT_TEMP_C
    ambient_temp_c: float = AMBIENT_TEMP_C
    internal_resistance_ohm: float = _INITIAL_IR_OHM
    cycle_count: float = 0.0
    cell_count: int = 96  # 96s pack -> ~4V/cell nominal, a common EV pack topology
    cells: list[Cell] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.cells:
            per_cell = self.pack_voltage_v / self.cell_count
            self.cells = [Cell(voltage_v=per_cell) for _ in range(self.cell_count)]

    @property
    def true_soh_fraction(self) -> float:
        """The pack's OWN ground truth (capacity/initial_capacity) - not
        Jetstan's estimate of it. A SIL test compares the real SOH
        service's *output* against this to judge estimate quality; this
        module never calls into ``software.soh`` itself."""
        return self.usable_capacity_ah / self.rated_capacity_ah


@dataclass
class SensorReading:
    """One tick's worth of what real Arduino/vehicle sensors would report -
    the exact fields software.gen_sample.simulator.SensorSample and the
    Arduino TLM: frame both already carry, so this is directly usable as
    a drop-in source for either."""

    timestamp: float
    pack_voltage_v: float
    pack_current_a: float
    pack_temp_c: float
    ambient_temp_c: float
    speed_kph: float


class VirtualVehicle:
    """Deterministic, stateful battery+drivetrain model - the single
    source of physical truth a SIL test drives, then feeds into the real
    runtime through whatever boundary it's testing (serial telemetry,
    direct SOC calculation, SOH cycle records).
    """

    def __init__(self, seed: int = 0, pack: BatteryPack | None = None) -> None:
        self._rng = random.Random(seed)
        self.pack = pack or BatteryPack()
        self.speed_kph = 0.0
        self._elapsed_s = 0.0
        self._charge_accumulator_ah = 0.0  # tracks throughput toward the next full-equivalent cycle

    def tick(self, mode: DriveMode, dt_seconds: float = 1.0) -> SensorReading:
        """Advance the simulation by ``dt_seconds`` under ``mode`` and
        return the resulting sensor reading. Every call is a pure
        function of (current state, mode, dt, the seeded RNG's next
        draw) - given the same seed and the same sequence of
        ``tick()`` calls, the output is byte-identical every run.
        """
        pack = self.pack
        target_current = _MODE_TARGET_CURRENT_A[mode]
        # First-order lag toward the target current, not an instant jump -
        # same "smoothly drifting, not teleporting" reasoning
        # software.gen_sample.simulator.SensorSimulator already uses.
        pack.pack_current_a += (target_current - pack.pack_current_a) * min(1.0, dt_seconds * 0.5)
        pack.pack_current_a += self._rng.uniform(-1.5, 1.5)

        # Voltage sags under discharge, recovers under charge - scaled by
        # internal resistance, which itself grows with cycling (a fading
        # pack sags more for the same current draw, matching real
        # electrochemistry directionally).
        sag = pack.pack_current_a * pack.internal_resistance_ohm * 2.0
        target_voltage = pack.open_circuit_voltage_v - sag
        pack.pack_voltage_v += (target_voltage - pack.pack_voltage_v) * min(1.0, dt_seconds * 0.3)
        pack.pack_voltage_v = _clamp(pack.pack_voltage_v, MIN_VOLTAGE_V, MAX_VOLTAGE_V)
        for cell in pack.cells:
            cell.voltage_v = pack.pack_voltage_v / pack.cell_count

        # Pack warms under load (both charge and discharge dissipate heat
        # through internal resistance), cools toward ambient otherwise.
        heating = abs(pack.pack_current_a) * 0.015 * dt_seconds
        cooling = (pack.pack_temp_c - pack.ambient_temp_c) * 0.02 * dt_seconds
        pack.pack_temp_c = _clamp(
            pack.pack_temp_c + heating - cooling + self._rng.uniform(-0.1, 0.1),
            MIN_TEMP_C, MAX_TEMP_C,
        )

        # Speed follows current draw loosely - positive current
        # (discharge) accelerates, negative (charge/regen) means
        # stationary/charging, matching each DriveMode's own intent.
        if mode in (DriveMode.CHARGING, DriveMode.FAST_CHARGING, DriveMode.IDLE):
            self.speed_kph = max(0.0, self.speed_kph - 20.0 * dt_seconds)
        else:
            target_speed = min(120.0, max(0.0, pack.pack_current_a * 0.8))
            self.speed_kph += (target_speed - self.speed_kph) * min(1.0, dt_seconds * 0.4)

        self._advance_cycle_count(dt_seconds)
        self._elapsed_s += dt_seconds

        return SensorReading(
            timestamp=self._elapsed_s,
            pack_voltage_v=round(pack.pack_voltage_v, 2),
            pack_current_a=round(pack.pack_current_a, 2),
            pack_temp_c=round(pack.pack_temp_c, 2),
            ambient_temp_c=round(pack.ambient_temp_c, 2),
            speed_kph=round(self.speed_kph, 1),
        )

    def _advance_cycle_count(self, dt_seconds: float) -> None:
        """One full-equivalent cycle = 2x rated_capacity_ah of cumulative
        throughput (a full discharge + a full charge) - same convention
        software.logic.calculations.process_sample already uses for its
        own cycle_count. Each completed cycle fades usable_capacity_ah
        and grows internal_resistance_ohm a little, in that same
        convention, so this simulator's own SOH trend and the real
        calculate_soh()'s trend move together."""
        pack = self.pack
        throughput_ah = abs(pack.pack_current_a) * (dt_seconds / 3600.0)
        self._charge_accumulator_ah += throughput_ah
        cycle_threshold_ah = 2 * pack.rated_capacity_ah
        while self._charge_accumulator_ah >= cycle_threshold_ah:
            self._charge_accumulator_ah -= cycle_threshold_ah
            pack.cycle_count += 1.0
            pack.usable_capacity_ah = max(0.0, pack.usable_capacity_ah - _CAPACITY_FADE_PER_CYCLE_AH)
            pack.internal_resistance_ohm += _IR_GROWTH_PER_CYCLE_OHM

    def run(self, mode: DriveMode, duration_seconds: float, dt_seconds: float = 1.0) -> list[SensorReading]:
        """Convenience: tick repeatedly under one steady mode and
        collect every reading - what most scenarios actually want."""
        steps = max(1, int(duration_seconds / dt_seconds))
        return [self.tick(mode, dt_seconds) for _ in range(steps)]


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))
