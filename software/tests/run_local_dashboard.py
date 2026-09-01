"""Run the real Jetstan dashboard locally, with SOH wired in using
simulated near-real cycle data - the terminal entry point for testing
this software before deployment.

    cd software
    pip install -e ".[dev,soh]"
    python tests/run_local_dashboard.py
    # then open http://localhost:8000

Deliberately does NOT modify ``software.test.server``: the production
dashboard app is imported unchanged, and the SOH router + background
prediction loop are attached to it here, at runtime, only for this local
test entry point. software.soh itself (model loading, scaling,
inference) is real production code (mirrors software.soc) - only the
*cycle data feeding it* is simulated, and only here, per this project's
"simulate near to real data via /tests only" testing convention
(software.gen_sample.simulator plays the same role for SOC's raw
telemetry, but as shipped production code - SOH's model is new enough
that its simulator stays test-only until real cycle data is available).
See software.soh.cycle_builder's docstring for the one disclosed
assumption in how simulated cycles become model input, and
software.soh.scaler's docstring for why predictions are
currently uncalibrated (a corrupted feature_scaler.pkl) - both are
surfaced live via GET /soh/status and the dashboard's own status label,
not hidden.
"""

from __future__ import annotations

import logging
import threading
import time

import uvicorn
from soh_cycle_simulator import SOHCycleSimulator

from software.soh.api import router as soh_router
from software.soh.exceptions import SOHError
from software.soh.service import get_service
from software.test.server import app

logger = logging.getLogger(__name__)

SOH_SAMPLE_INTERVAL_SECONDS = 5.0  # SOH changes over cycles, not seconds - no need to match /telemetry's 1s cadence

app.include_router(soh_router)


def _generate_soh_forever() -> None:
    simulator = SOHCycleSimulator()
    while True:
        try:
            cycles = simulator.next_window()
            get_service().estimate_soh(cycles)
        except SOHError:
            logger.exception("Simulated SOH prediction failed; retrying next tick.")
        except Exception:  # noqa: BLE001 - e.g. TensorFlow missing/still installing; keep the loop alive
            logger.exception("Unexpected error generating simulated SOH; retrying next tick.")
        time.sleep(SOH_SAMPLE_INTERVAL_SECONDS)


def main() -> None:
    threading.Thread(target=_generate_soh_forever, daemon=True).start()
    print("Jetstan dashboard (with simulated SOH) starting at http://localhost:8000")
    print("First SOH reading may take a while: TensorFlow + the SavedModel load lazily on first use.")
    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
