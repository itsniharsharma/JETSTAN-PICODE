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
import os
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
    MAX_RUN_PERCENT,
    max_rpm_from_env,
    read_motor_state,
    read_test_result,
    write_run_request,
    write_stop_request,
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
app.state.last_motor_request_id = None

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


_ENV_USE_ARDUINO_PACK_VOLTAGE = "DASHBOARD_USE_ARDUINO_PACK_VOLTAGE"


def _overlay_real_readings(sample: SensorSample) -> SensorSample:
    """Replace simulated readings with the real Arduino ones - but only
    where the real reading actually means what the simulated one does.

    - Temperature: only when the Arduino flags it valid (``t_valid``). An
      invalid reading is its firmware's untouched 25.0 default with no
      sensor answering - never shown as a measurement.
    - Pack voltage: only when DASHBOARD_USE_ARDUINO_PACK_VOLTAGE is set.
      The Arduino's voltage input is a bench-level divider (0-25 V) unless
      someone wires it to the traction pack; feeding that into a pack
      model would make the SOC figure meaningless.

    Falls back to the simulator's own values otherwise (no Arduino, stale
    reading, or a dev machine with no hardware at all).
    """
    real = read_latest_telemetry(ArduinoConfig.from_env().state_dir)
    if real is None:
        return sample
    updates: dict[str, float] = {}
    if real.pack_temp_valid is True:
        updates["pack_temp_c"] = real.pack_temp_c
    if os.environ.get(_ENV_USE_ARDUINO_PACK_VOLTAGE, "").strip().lower() in {"1", "true", "yes", "on"}:
        updates["pack_voltage_v"] = real.pack_voltage_v
    return replace(sample, **updates) if updates else sample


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
    speed_percent: int = Field(..., ge=0, le=MAX_RUN_PERCENT)


# A RUNNING report older than this is not trusted: while the motor runs,
# serial_telemetry.py heartbeats (and so refreshes the state) every ~1s.
_MOTOR_STATE_STALE_SECONDS = 5.0


@app.post("/motor/speed")
def set_motor_speed(request: Request, body: MotorSpeedRequest) -> dict:
    """Set the motor's continuous speed from the dashboard slider.

    ``speed_percent`` 1-100 asks jetstan-agent (the only process that
    talks to the Arduino) for a continuous run at that duty cycle - a
    speed change if it's already running, no stop in between; 0 asks it
    to stop. This only records the request (``motor_control``'s shared
    request file); the outcome - and the speed the Arduino actually
    confirmed - comes back through GET /motor/speed.
    """
    state_dir = ArduinoConfig.from_env().state_dir
    try:
        if body.speed_percent == 0:
            motor_request = write_stop_request(state_dir)
        else:
            motor_request = write_run_request(state_dir, body.speed_percent)
    except OSError as exc:
        logger.error("Failed to write motor request: %s", exc)
        raise HTTPException(
            status_code=500,
            detail=(
                f"Could not write the motor request ({exc}). The dashboard needs write "
                f"access to {state_dir}, shared with jetstan-agent - the container is "
                "started that way by jetstan-agent 0.2.25 or later."
            ),
        ) from exc
    request.app.state.last_motor_speed_percent = body.speed_percent
    request.app.state.last_motor_request_id = motor_request.request_id
    return {"requested_percent": body.speed_percent, "status": "requested"}


@app.get("/motor/speed")
def get_motor_speed(request: Request) -> dict:
    """The motor's confirmed state, as last reported by the Arduino itself,
    plus the outcome of this dashboard's latest request.

    ``speed_percent``/``rpm`` are what the Arduino confirmed, not what was
    requested; ``rpm`` is ``speed_percent`` of ``max_rpm`` (MOTOR_MAX_RPM)
    - PWM duty, not a measured speed (there is no encoder). A RUNNING
    report that has gone stale (heartbeats stopped) is reported as
    ``unknown`` rather than trusted.
    """
    max_rpm = max_rpm_from_env()
    state_dir = ArduinoConfig.from_env().state_dir
    reported = read_motor_state(state_dir)

    state, percent = "unknown", None
    if reported is not None:
        stale = time.time() - reported["timestamp"] > _MOTOR_STATE_STALE_SECONDS
        if reported["state"] == "RUNNING" and stale:
            state = "unknown"
        else:
            state = reported["state"]
            percent = reported["percent"] if state == "RUNNING" else 0

    last_result = None
    request_id = request.app.state.last_motor_request_id
    if request_id is not None:
        result = read_test_result(state_dir)
        if result is not None and result.get("request_id") == request_id:
            completed_at = result.get("completed_at")
            last_result = {
                "passed": result.get("passed"),
                "detail": result.get("detail"),
                "reason_code": result.get("reason_code"),
                # Server-side age: the browser's clock may not match the Pi's.
                "age_seconds": (
                    round(time.time() - float(completed_at), 1) if completed_at is not None else None
                ),
            }

    return {
        "state": state,
        "speed_percent": percent,
        "rpm": round(percent * max_rpm / 100) if percent is not None else None,
        "max_rpm": max_rpm,
        "max_percent": MAX_RUN_PERCENT,
        "requested_percent": request.app.state.last_motor_speed_percent,
        "last_result": last_result,
    }
