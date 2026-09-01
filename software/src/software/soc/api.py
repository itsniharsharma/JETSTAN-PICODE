"""HTTP transport for the SOC service - one of potentially several.

``router`` is a self-contained ``APIRouter`` under ``/soc``: it can be
run standalone (this module also builds a full ``app`` for that) or
mounted into another FastAPI app (``app.include_router(software.soc.api.router)``)
without any changes here - unchanged from before this integration, and
exactly how ``test/server.py`` already mounts it.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from software.soc.exceptions import (
    InferenceError,
    InsufficientHistoryError,
    InvalidTelemetryError,
    ModelLoadError,
    ScalerLoadError,
)
from software.soc.model import ONNXModel
from software.soc.schemas import ErrorResponse, ModelStatusResponse, SOCResponse, TelemetryRequest
from software.soc.service import get_model_status, get_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/soc", tags=["soc"])


@router.post(
    "/predict",
    response_model=SOCResponse,
    responses={
        422: {"model": ErrorResponse},
        425: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
    },
)
def predict_soc(request: TelemetryRequest) -> SOCResponse:
    """Submit one telemetry reading and get a fresh SOC prediction, once
    the rolling 64-sample window is full."""
    try:
        service = get_service()
        return service.estimate_soc(request.voltage_v, request.current_a, request.temperature_c)
    except InvalidTelemetryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except InsufficientHistoryError as exc:
        raise HTTPException(status_code=425, detail=str(exc)) from exc
    except (ModelLoadError, ScalerLoadError) as exc:
        raise HTTPException(status_code=503, detail=f"SOC model unavailable: {exc}") from exc
    except InferenceError as exc:
        raise HTTPException(status_code=500, detail=f"SOC inference failed: {exc}") from exc


@router.get(
    "",
    response_model=SOCResponse | dict,
    responses={503: {"model": ErrorResponse}},
)
def latest_soc() -> SOCResponse | dict:
    """The most recent prediction, or ``{}`` if none has happened yet -
    same "empty object means no data yet" convention
    ``software/test/server.py``'s ``/telemetry`` endpoint already uses.
    ``{}`` now also covers "the 64-sample window isn't full yet", not
    just "no telemetry has arrived at all" - both look the same from
    here, by design (see api's own predict_soc for the distinguishable,
    425-coded version of this same condition). A service that can't even
    be constructed (missing model/scaler) is a real 503, though - not
    silently reported as "no data yet"."""
    try:
        latest = get_service().get_latest()
    except (ModelLoadError, ScalerLoadError) as exc:
        raise HTTPException(status_code=503, detail=f"SOC model unavailable: {exc}") from exc
    return latest if latest is not None else {}


@router.get("/status", response_model=ModelStatusResponse)
def model_status() -> ModelStatusResponse:
    """Whether the ONNX model (and scaler) are loaded - for health checks
    and the dashboard's "Model status" indicator. Prefers the real
    service (for an accurate ``sample_count``) when one is already up,
    but falls back to the standalone check rather than 503-ing: this
    endpoint must stay reachable and diagnostic even when the service
    itself can't be constructed (e.g. the still-missing
    feature_scaler.npz) - that's exactly the kind of thing it exists to
    report."""
    try:
        return get_service().model_status()
    except (ModelLoadError, ScalerLoadError):
        return get_model_status()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Load the ONNX model once, at startup - never per-prediction.

    A failure here is logged, not fatal: the app still starts (so
    ``/soc/status`` can report "not loaded" instead of the whole service
    being unreachable), and the same error surfaces cleanly to the first
    real prediction request via the singleton's own lazy-load attempt.
    """
    try:
        ONNXModel.instance()
    except ModelLoadError:
        logger.exception("SOC model failed to preload at startup.")
    yield


app = FastAPI(title="Jetstan SOC Inference", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)

# The previous implementation also served a standalone dashboard page
# (soc_dashboard.html) at "/" here for running this module on its own.
# That file is gone (this whole package was replaced down to just the
# new .onnx before this integration - see the integration report) and
# its content isn't recoverable, so it's not being fabricated back in.
# software/test/server.py (the actual dashboard) only ever imports
# `router`, never this standalone `app` or its own "/" route, so nothing
# real depends on this. "/" now just points callers at the real routes.
@app.get("/")
def get_root() -> dict:
    return {"routes": ["/soc", "/soc/predict", "/soc/status"]}
