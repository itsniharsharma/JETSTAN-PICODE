"""Tests for software.soh.cycle_builder."""

from __future__ import annotations

import pytest

from software.soh.config import CHARGE_LENGTH, DISCHARGE_LENGTH, FEATURE_COUNT
from software.soh.cycle_builder import build_charging_tensor, build_discharging_tensor
from software.soh.exceptions import InvalidCycleDataError
from software.soh.schemas import CycleRecord


def _cycle(**overrides) -> CycleRecord:
    defaults = dict(
        qc=2.05, qd=2.0, ir=0.06, tmax=36.0, tmin=28.0, tavg=32.0,
        chargetime=5100.0, cycle_number=42.0,
        charge_duration_s=5100.0, discharge_duration_s=3200.0,
    )
    defaults.update(overrides)
    return CycleRecord(**defaults)


def test_charging_tensor_has_the_shape_the_savedmodel_expects() -> None:
    cycles = [_cycle(cycle_number=n) for n in (1, 2, 3)]
    tensor = build_charging_tensor(cycles)

    assert len(tensor) == 3
    assert all(len(cycle) == CHARGE_LENGTH for cycle in tensor)
    assert all(len(row) == FEATURE_COUNT for cycle in tensor for row in cycle)


def test_discharging_tensor_has_the_shape_the_savedmodel_expects() -> None:
    cycles = [_cycle(cycle_number=n) for n in (1, 2, 3)]
    tensor = build_discharging_tensor(cycles)

    assert len(tensor) == 3
    assert all(len(cycle) == DISCHARGE_LENGTH for cycle in tensor)
    assert all(len(row) == FEATURE_COUNT for cycle in tensor for row in cycle)


def test_the_eight_scalar_features_are_constant_across_every_timestep() -> None:
    cycle = _cycle(qc=2.1, qd=1.95, ir=0.07, tmax=40.0, tmin=30.0, tavg=35.0, chargetime=5200.0, cycle_number=7.0)
    tensor = build_charging_tensor([cycle])

    scalars = tensor[0][0][:8]
    assert scalars == [2.1, 1.95, 0.07, 40.0, 30.0, 35.0, 5200.0, 7.0]
    assert all(row[:8] == scalars for row in tensor[0])


def test_time_ramps_from_zero_to_the_cycles_own_duration() -> None:
    cycle = _cycle(charge_duration_s=5100.0)
    tensor = build_charging_tensor([cycle])

    time_column = [row[8] for row in tensor[0]]
    assert time_column[0] == 0.0
    assert time_column[-1] == pytest.approx(5100.0)
    assert time_column == sorted(time_column)  # monotonically increasing


def test_charge_and_discharge_use_their_own_independent_durations() -> None:
    cycle = _cycle(charge_duration_s=5100.0, discharge_duration_s=3200.0)

    charging_time = build_charging_tensor([cycle])[0][-1][8]
    discharging_time = build_discharging_tensor([cycle])[0][-1][8]

    assert charging_time == pytest.approx(5100.0)
    assert discharging_time == pytest.approx(3200.0)


def test_empty_cycle_list_is_rejected() -> None:
    with pytest.raises(InvalidCycleDataError):
        build_charging_tensor([])


def test_nan_scalar_feature_is_rejected() -> None:
    cycle = _cycle(ir=float("nan"))
    with pytest.raises(InvalidCycleDataError, match="ir"):
        build_charging_tensor([cycle])
