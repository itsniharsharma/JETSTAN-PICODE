"""Tests for the test-only SOH cycle simulator (soh_cycle_simulator.py,
this same directory)."""

from __future__ import annotations

from soh_cycle_simulator import SOHCycleSimulator

from software.soh.config import CYCLES_PER_SUBSAMPLE


def test_next_window_always_returns_cycles_per_subsample_records() -> None:
    simulator = SOHCycleSimulator()

    window = simulator.next_window()

    assert len(window) == CYCLES_PER_SUBSAMPLE


def test_window_is_oldest_first_by_cycle_number() -> None:
    simulator = SOHCycleSimulator(start_cycle_number=1)

    window = simulator.next_window()

    cycle_numbers = [c.cycle_number for c in window]
    assert cycle_numbers == sorted(cycle_numbers)


def test_capacity_fades_across_many_windows() -> None:
    simulator = SOHCycleSimulator()

    first_qd = simulator.next_window()[-1].qd
    for _ in range(200):
        last_qd = simulator.next_window()[-1].qd

    assert last_qd < first_qd  # capacity trends down, not just noise


def test_durations_are_positive_and_features_are_finite() -> None:
    simulator = SOHCycleSimulator()

    for cycle in simulator.next_window():
        assert cycle.charge_duration_s > 0
        assert cycle.discharge_duration_s > 0
        for value in (cycle.qc, cycle.qd, cycle.ir, cycle.tmax, cycle.tmin, cycle.tavg):
            assert value == value  # not NaN
