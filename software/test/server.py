"""Serves simulated EV telemetry (SoC/SoH/RUL + raw readings) over HTTP.

Run locally:
    uvicorn software.test.server:app --host 0.0.0.0 --port 8000

Then, in another terminal, expose it publicly:
    ngrok http 8000

``/`` serves the dashboard page; ``/telemetry`` serves the latest reading
as JSON, which the dashboard polls.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from software.gen_sample.simulator import SensorSimulator
from software.logic.calculations import BatteryState, process_sample

SAMPLE_INTERVAL_SECONDS = 1.0
FRONTEND_PATH = Path(__file__).resolve().parent.parent / "frontend" / "index.html"

logger = logging.getLogger(__name__)

app = FastAPI(title="Jetstan EV Telemetry")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Read once at startup, not per-request: it's a static asset, and a running
# process should always serve exactly what it loaded at startup - the same
# rule the OTA agent itself follows (code changes need a restart to apply).
_DASHBOARD_HTML = FRONTEND_PATH.read_text()

app.state.simulator = SensorSimulator()
app.state.battery_state = BatteryState()
app.state.latest_reading = None
app.state.lock = threading.Lock()


def _generate_forever(app: FastAPI) -> None:
    """Background loop: produce one new reading every SAMPLE_INTERVAL_SECONDS.

    Guards each iteration so one bad sample can't silently kill the loop
    and freeze the dashboard with no indication of why.
    """
    while True:
        try:
            sample = app.state.simulator.sample()
            reading = process_sample(sample, app.state.battery_state, SAMPLE_INTERVAL_SECONDS)
            with app.state.lock:
                app.state.latest_reading = reading
        except Exception:  # noqa: BLE001 - keep the loop alive regardless
            logger.exception("Telemetry generation failed; retrying next tick.")
        time.sleep(SAMPLE_INTERVAL_SECONDS)


threading.Thread(target=_generate_forever, args=(app,), daemon=True).start()


@app.get("/telemetry")
def get_telemetry(request: Request) -> dict:
    with request.app.state.lock:
        reading = request.app.state.latest_reading
    return asdict(reading) if reading is not None else {}


@app.get("/", response_class=HTMLResponse)
def get_dashboard() -> str:
    return _DASHBOARD_HTML
