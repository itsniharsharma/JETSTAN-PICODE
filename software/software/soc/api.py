"""HTTP transport for the SOC service - one of potentially several.

``router`` is a self-contained ``APIRouter`` under ``/soc``: it can be
run standalone (this module also builds a full ``app`` for that - see
``README.md`` for the run command) or mounted into another FastAPI app
later (``app.include_router(software.soc.api.router)``) without any
changes here. Either way, this file's only job is translating HTTP
in/out of ``SOCService`` - every actual rule (validation, feature
engineering, inference) lives below it, in ``service.py`` and beyond.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from software.soc.exceptions import InferenceError, InvalidTelemetryError, ModelLoadError
from software.soc.model import ONNXModel
from software.soc.schemas import ErrorResponse, ModelStatusResponse, SOCResponse, TelemetryRequest
from software.soc.service import get_service

logger = logging.getLogger(__name__)

_DASHBOARD_PATH = Path(__file__).resolve().parent / "soc_dashboard.html"

router = APIRouter(prefix="/soc", tags=["soc"])


@router.post(
    "/predict",
    response_model=SOCResponse,
    responses={422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def predict_soc(request: TelemetryRequest) -> SOCResponse:
    """Submit one telemetry reading and get a fresh SOC prediction."""
    service = get_service()
    try:
        return service.estimate_soc(request.voltage_v, request.current_a, request.temperature_c)
    except InvalidTelemetryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelLoadError as exc:
        raise HTTPException(status_code=503, detail=f"SOC model unavailable: {exc}") from exc
    except InferenceError as exc:
        raise HTTPException(status_code=500, detail=f"SOC inference failed: {exc}") from exc


@router.get("", response_model=SOCResponse | dict)
def latest_soc() -> SOCResponse | dict:
    """The most recent prediction, or ``{}`` if none has happened yet -
    the same "empty object means no data yet" convention
    ``software/test/server.py``'s ``/telemetry`` endpoint already uses."""
    latest = get_service().get_latest()
    return latest if latest is not None else {}


@router.get("/status", response_model=ModelStatusResponse)
def model_status() -> ModelStatusResponse:
    """Whether the ONNX model is loaded - for health checks and the
    dashboard's "Model status" indicator."""
    return get_service().model_status()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Load the ONNX model once, at startup - never per-request.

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

# Read once at startup, not per-request - same rule the main dashboard's
# index.html follows (see software/test/server.py).
_DASHBOARD_HTML = _DASHBOARD_PATH.read_text()


@app.get("/", response_class=HTMLResponse)
def get_dashboard() -> str:
    return _DASHBOARD_HTML
