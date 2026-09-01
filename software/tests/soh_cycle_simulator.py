"""Simulates near-realistic NASA-B0005-scale charge/discharge cycle
summaries for local SOH testing - test-only, deliberately not part of
the shipped ``software`` package (see ``run_local_dashboard.py``'s own
docstring for why this lives here instead of ``software/gen_sample/``).

Loosely scaled to the same battery this model was trained on
(``model_config.json``: ``"battery": "B0005"``, a ~2Ah 18650 cell): QC/QD
slowly fade with cycling, IR slowly rises, pack temperature and
chargetime drift plausibly - not a replay of real NASA dataset rows (no
such data is shipped here), just a smoothly-degrading synthetic stream
in the right ballpark, the same spirit as
``software/gen_sample/simulator.py``'s own SOC telemetry simulator.
"""

from __future__ import annotations

import random

from software.soh.config import CYCLES_PER_SUBSAMPLE
from software.soh.schemas import CycleRecord

RATED_CAPACITY_AH = 2.0
INITIAL_IR_OHM = 0.055
INITIAL_CHARGE_DURATION_S = 3600.0 * 1.4  # ~84 min, plausible for a CC-CV charge to ~2Ah
DISCHARGE_DURATION_S = 3600.0 * 0.9  # ~54 min at roughly a 1C-ish discharge

# Capacity fade + resistance growth per cycle, in the ballpark of a
# ~500-800 cycle service life to 80% SOH for this cell class - not the
# real B0005 degradation curve (not shipped here), just plausible.
CAPACITY_FADE_PER_CYCLE_AH = 0.0007
IR_GROWTH_PER_CYCLE_OHM = 0.00006
CHARGE_TIME_GROWTH_PER_CYCLE_S = 1.2


class SOHCycleSimulator:
    """Generates one new (degraded-from-the-last) cycle per call, and
    keeps a rolling window of the most recent ``CYCLES_PER_SUBSAMPLE``
    cycles ready for the model."""

    def __init__(self, start_cycle_number: int = 1) -> None:
        self._cycle_number = start_cycle_number
        self._qd = RATED_CAPACITY_AH
        self._ir = INITIAL_IR_OHM
        self._chargetime = INITIAL_CHARGE_DURATION_S
        self._window: list[CycleRecord] = []
        for _ in range(CYCLES_PER_SUBSAMPLE):
            self._advance()

    def _advance(self) -> None:
        """Produce the next cycle, nudged from the last (smooth
        degradation plus a bit of measurement noise), and push it onto
        the rolling window."""
        self._qd = max(0.0, self._qd - CAPACITY_FADE_PER_CYCLE_AH + random.uniform(-0.0003, 0.0003))
        qc = self._qd + random.uniform(0.01, 0.04)  # charge capacity slightly exceeds usable discharge capacity
        self._ir = max(0.0, self._ir + IR_GROWTH_PER_CYCLE_OHM + random.uniform(-0.00002, 0.00002))
        self._chargetime = max(0.0, self._chargetime + CHARGE_TIME_GROWTH_PER_CYCLE_S + random.uniform(-5.0, 5.0))

        tavg = 32.0 + random.uniform(-2.0, 2.0)
        tspread = random.uniform(4.0, 9.0)

        record = CycleRecord(
            qc=round(qc, 4),
            qd=round(self._qd, 4),
            ir=round(self._ir, 5),
            tmax=round(tavg + tspread / 2, 2),
            tmin=round(tavg - tspread / 2, 2),
            tavg=round(tavg, 2),
            chargetime=round(self._chargetime, 1),
            cycle_number=float(self._cycle_number),
            charge_duration_s=round(self._chargetime, 1),
            discharge_duration_s=round(DISCHARGE_DURATION_S + random.uniform(-120.0, 120.0), 1),
        )
        self._cycle_number += 1
        self._window.append(record)
        if len(self._window) > CYCLES_PER_SUBSAMPLE:
            self._window.pop(0)

    def next_window(self) -> list[CycleRecord]:
        """Advance by one cycle and return the current rolling window of
        the last ``CYCLES_PER_SUBSAMPLE`` cycles, oldest first - exactly
        the shape ``software.soh.service.SOHService.estimate_soh``
        expects."""
        self._advance()
        return list(self._window)
