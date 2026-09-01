"""Builds the model's (cycles, timesteps, 9) input tensors from a small
number of per-cycle summary records.

**Disclosed assumption, not a guess presented as fact**: the deployment
package's own contract (``jetstan_soh_contract.json``, ``model_config.json``)
confirms shapes - ``charging_input: (1, 3, 582, 9)``,
``discharging_input: (1, 3, 179, 9)`` (see config.py) - but says nothing
about how the 9 named features (QC, QD, IR, Tmax, Tmin, Tavg, chargetime,
cycle_number, Time) are meant to vary *within* those 582/179 timesteps.
QC/QD/IR/Tmax/Tmin/Tavg/chargetime/cycle_number are, by their own names,
single scalars that describe a WHOLE cycle - they cannot meaningfully
differ timestep-to-timestep within one cycle. This module therefore
broadcasts those 8 features as a constant value across every timestep of
that cycle, and treats ``Time`` as the one feature that genuinely varies
per-timestep: an evenly-spaced ramp from 0 to that cycle's
charge/discharge duration.

This is the most defensible reading of the shapes actually confirmed,
but it has NOT been verified against the original training pipeline (no
training/preprocessing script shipped alongside the model artifacts). If
predictions look wrong, this broadcast assumption - not the model or the
scaler - is the first place to check. Isolated in its own module
specifically so it's easy to find and correct without touching model
loading or the service layer.
"""

from __future__ import annotations

from software.soh.config import CHARGE_LENGTH, DISCHARGE_LENGTH, FEATURE_NAMES
from software.soh.exceptions import InvalidCycleDataError
from software.soh.schemas import CycleRecord


def _cycle_scalars(cycle: CycleRecord) -> list[float]:
    """The 8 per-cycle scalar features, in FEATURE_NAMES order minus "Time"."""
    return [
        cycle.qc,
        cycle.qd,
        cycle.ir,
        cycle.tmax,
        cycle.tmin,
        cycle.tavg,
        cycle.chargetime,
        cycle.cycle_number,
    ]


def _build_phase(cycle: CycleRecord, length: int, duration_s: float) -> list[list[float]]:
    """One cycle's (length, 9) sequence: the 8 scalars broadcast constant,
    Time ramping evenly from 0 to duration_s (or all zeros if length==1)."""
    scalars = _cycle_scalars(cycle)
    if length <= 1:
        return [scalars + [0.0] for _ in range(max(length, 0))]
    step = duration_s / (length - 1)
    return [scalars + [round(i * step, 6)] for i in range(length)]


def build_charging_tensor(cycles: list[CycleRecord]) -> list[list[list[float]]]:
    """(cycles, CHARGE_LENGTH, 9) - oldest cycle first, matching ``cycles`` order."""
    _validate_cycles(cycles)
    return [_build_phase(cycle, CHARGE_LENGTH, cycle.charge_duration_s) for cycle in cycles]


def build_discharging_tensor(cycles: list[CycleRecord]) -> list[list[list[float]]]:
    """(cycles, DISCHARGE_LENGTH, 9) - oldest cycle first, matching ``cycles`` order."""
    _validate_cycles(cycles)
    return [_build_phase(cycle, DISCHARGE_LENGTH, cycle.discharge_duration_s) for cycle in cycles]


def _validate_cycles(cycles: list[CycleRecord]) -> None:
    if not cycles:
        raise InvalidCycleDataError("At least one cycle is required.")
    for cycle in cycles:
        for name, value in zip(
            ("qc", "qd", "ir", "tmax", "tmin", "tavg", "chargetime", "cycle_number"),
            _cycle_scalars(cycle),
        ):
            if value != value:  # NaN check without importing math for one use
                raise InvalidCycleDataError(f"cycle.{name} is NaN.")
    assert len(FEATURE_NAMES) == 9  # documents the 8-scalars-plus-Time assumption above
