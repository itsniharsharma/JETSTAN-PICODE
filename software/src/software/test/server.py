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
from dataclasses import asdict, replace
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from software.arduino_updates.config import ArduinoConfig
from software.gen_sample.simulator import SensorSample, SensorSimulator
from software.logic.calculations import BatteryState, process_sample
from software.sensors.motor_control import (
    MAX_SPEED_PERCENT,
    MAX_TEST_DURATION_SECONDS,
    MAX_TEST_TARGET_PERCENT,
    MIN_SPEED_PERCENT,
    MIN_TEST_TARGET_PERCENT,
    write_test_request,
)
from software.sensors.telemetry_store import read_latest_telemetry
from software.soc.api import router as soc_router
from software.soc.exceptions import InsufficientHistoryError, SOCError
from software.soc.model import ONNXModel
from software.soc.service import get_service
from software.updater import current_version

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
# software/soc/ is otherwise fully standalone (its own app, its own port -
# see software/soc/api.py and README.md) - mounting its router here is the
# one explicitly-designed extension point, so the SOC prediction shows up
# on the same page/port/ngrok tunnel as everything else instead of a
# second, separately-tunneled service.
app.include_router(soc_router)

# Read once at startup, not per-request: it's a static asset, and a running
# process should always serve exactly what it loaded at startup - the same
# rule the OTA agent itself follows (code changes need a restart to apply).
_DASHBOARD_HTML = FRONTEND_PATH.read_text()

app.state.simulator = SensorSimulator()
app.state.battery_state = BatteryState()
app.state.latest_reading = None
app.state.lock = threading.Lock()
app.state.last_motor_speed_percent = None

# Load the SOC model once, here at startup - never per-prediction. This
# process has no lifespan hook of its own (unlike software/soc/api.py
# when run standalone), so this is the equivalent eager-load point.
try:
    ONNXModel.instance()
except SOCError:
    logger.exception("SOC model failed to preload at startup.")


def _generate_forever(app: FastAPI) -> None:
    """Background loop: produce one new reading every SAMPLE_INTERVAL_SECONDS.

    Guards each iteration so one bad sample can't silently kill the loop
    and freeze the dashboard with no indication of why.
    """
    while True:
        try:
            sample = app.state.simulator.sample()
            sample = _overlay_real_readings(sample)
            reading = process_sample(sample, app.state.battery_state, SAMPLE_INTERVAL_SECONDS)
            with app.state.lock:
                app.state.latest_reading = reading
        except Exception:  # noqa: BLE001 - keep the loop alive regardless
            logger.exception("Telemetry generation failed; retrying next tick.")
        else:
            _update_soc_prediction(sample)
        time.sleep(SAMPLE_INTERVAL_SECONDS)


def _update_soc_prediction(sample: SensorSample) -> None:
    """Feed the same tick's voltage/current/temperature into the SOC
    service, so GET /soc updates in lockstep with GET /telemetry -
    a separate try/except from the block above: a SOC failure (e.g. the
    model didn't load) must not stop the main dashboard's own telemetry
    from updating, and vice versa.
    """
    try:
        get_service().estimate_soc(sample.pack_voltage_v, sample.pack_current_a, sample.pack_temp_c)
    except InsufficientHistoryError as exc:
        # Expected, not a failure: the model needs a full window of
        # samples (one per tick) before its first prediction, so every
        # tick of the first ~minute after startup lands here. Logging a
        # traceback for each one buried real errors in noise.
        logger.debug("SOC model warming up: %s", exc)
    except SOCError:
        logger.exception("SOC prediction failed; retrying next tick.")


def _overlay_real_readings(sample: SensorSample) -> SensorSample:
    """Replace simulated voltage/temperature with the real Arduino reading,
    if one's been published recently to the shared state directory.

    Falls back to the simulator's own values otherwise (no Arduino
    connected, telemetry not enabled, or this dashboard simply running
    on a dev machine with no hardware at all) - current/speed stay
    simulated either way, this project's own choice for now.
    """
    real = read_latest_telemetry(ArduinoConfig.from_env().state_dir)
    if real is None:
        return sample
    return replace(sample, pack_voltage_v=real.pack_voltage_v, pack_temp_c=real.pack_temp_c)


threading.Thread(target=_generate_forever, args=(app,), daemon=True).start()


@app.get("/telemetry")
def get_telemetry(request: Request) -> dict:
    with request.app.state.lock:
        reading = request.app.state.latest_reading
    return asdict(reading) if reading is not None else {}


class HealthResponse(BaseModel):
    """A coherent health taxonomy for this process - see
    docs/architecture/system-architecture.md's "Health Model" section
    for why this exists (avoiding "running = True" as the only signal).
    Only reports on what THIS process actually knows about; it never
    reaches into jetstan-agent's own process or systemd state, which
    this process has no visibility into.
    """

    process: str = "healthy"  # if this handler runs at all, the process itself is up
    software_version: str | None = None
    hardware: str  # "connected" (fresh real telemetry) | "unavailable" (none, or stale)
    soc_model: str  # "loaded" | "not_loaded"


@app.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    real_reading = read_latest_telemetry(ArduinoConfig.from_env().state_dir)
    return HealthResponse(
        software_version=current_version(),
        hardware="connected" if real_reading is not None else "unavailable",
        soc_model="loaded" if ONNXModel.is_loaded() else "not_loaded",
    )


@app.get("/", response_class=HTMLResponse)
def get_dashboard() -> str:
    return _DASHBOARD_HTML


class MotorSpeedRequest(BaseModel):
    speed_percent: int = Field(..., ge=MIN_SPEED_PERCENT, le=MAX_SPEED_PERCENT)


@app.post("/motor/speed")
def set_motor_speed(request: Request, body: MotorSpeedRequest) -> dict:
    """Drive the Arduino's existing bounded ARM->TEST->SAFE sequence at the
    requested speed - the same protocol ``jetstan-ev test-motor`` already
    uses successfully (see ``serial_telemetry.py``). This dashboard used to
    write a raw ``CMD:{"speed":N}`` line instead
    (``motor_control.write_speed_command``), but ``motor_test.ino`` has no
    handler for that command at all - it was silently ignored on every
    single request, which is why the slider always reported "sent" while
    the motor never moved. Reusing the bounded test sequence means every
    request auto-stops on its own within ``MAX_TEST_DURATION_SECONDS``
    (a firmware-enforced limit, not just a Python-side one); the
    dashboard's own JS re-issues this call every few seconds to simulate a
    continuous hold (see frontend/index.html) rather than asking firmware
    for anything open-ended.

    ``speed_percent == 0`` means "stop": no new test is requested, and
    whatever's currently running expires on its own regardless, since
    nothing here ever runs longer than the bounded test window.
    """
    if body.speed_percent == 0:
        request.app.state.last_motor_speed_percent = 0
        return {"speed_percent": 0, "status": "stopping"}

    target_percent = min(max(body.speed_percent, MIN_TEST_TARGET_PERCENT), MAX_TEST_TARGET_PERCENT)
    try:
        write_test_request(
            ArduinoConfig.from_env().state_dir,
            target_percent=target_percent,
            duration_seconds=MAX_TEST_DURATION_SECONDS,
        )
    except OSError as exc:
        # Most likely cause: this process isn't running as (or in the
        # group of) the state directory's owner. jetstan-agent.service
        # runs as the unprivileged `jetstan` account, and systemd's
        # StateDirectory= makes /var/lib/jetstan writable by that account
        # specifically - a dashboard started manually as a different user
        # (e.g. `pi`) can fail to write here even though the request
        # itself was perfectly valid. Surfaced explicitly rather than
        # left as an opaque 500 with no clue what actually happened.
        logger.error("Failed to write motor test request: %s", exc)
        raise HTTPException(
            status_code=500,
            detail=(
                f"Could not write the command file ({exc}). This usually means "
                "this dashboard process doesn't have write access to the Arduino "
                "state directory - check it's running as (or in the group of) "
                "the account that owns it."
            ),
        ) from exc
    request.app.state.last_motor_speed_percent = target_percent
    return {"speed_percent": target_percent, "status": "requested"}


@app.get("/motor/speed")
def get_motor_speed(request: Request) -> dict:
    """The last speed requested from this dashboard session - lets a
    freshly loaded page sync its slider instead of guessing.

    In-memory only, not read back from the request state file: the
    bounded test request this now drives is itself short-lived and
    self-expiring, so there's no meaningful "current" value left on disk
    to recover once this process has restarted anyway.
    """
    return {"speed_percent": request.app.state.last_motor_speed_percent}
