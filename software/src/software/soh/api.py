"""HTTP transport for the SOH service - mirrors ``software/soc/api.py``.

``router`` is a self-contained ``APIRouter`` under ``/soh``: mountable
into another FastAPI app (``app.include_router(software.soh.api.router)``)
without any changes here, same as SOC's own router.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from software.soh.exceptions import InferenceError, InvalidCycleDataError, ModelLoadError
from software.soh.model import SOHModel
from software.soh.schemas import ErrorResponse, ModelStatusResponse, SOHRequest, SOHResponse
from software.soh.service import get_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/soh", tags=["soh"])


@router.post(
    "/predict",
    response_model=SOHResponse,
    responses={422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
)
def predict_soh(request: SOHRequest) -> SOHResponse:
    """Submit the last few cycles and get a fresh SOH prediction."""
    service = get_service()
    try:
        return service.estimate_soh(request.cycles)
    except InvalidCycleDataError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelLoadError as exc:
        raise HTTPException(status_code=503, detail=f"SOH model unavailable: {exc}") from exc
    except InferenceError as exc:
        raise HTTPException(status_code=500, detail=f"SOH inference failed: {exc}") from exc


@router.get("", response_model=SOHResponse | dict)
def latest_soh() -> SOHResponse | dict:
    """The most recent prediction, or ``{}`` if none has happened yet -
    same "empty object means no data yet" convention as ``/soc`` and
    ``/telemetry``."""
    latest = get_service().get_latest()
    return latest if latest is not None else {}


@router.get("/status", response_model=ModelStatusResponse)
def model_status() -> ModelStatusResponse:
    """Whether the model is loaded and whether the scaler is genuinely
    calibrated."""
    return get_service().model_status()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    try:
        SOHModel.instance()
    except ModelLoadError:
        logger.exception("SOH model failed to preload at startup.")
    yield


app = FastAPI(title="Jetstan SOH Inference", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
