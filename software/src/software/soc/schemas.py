"""Request/response schemas for the SOC inference module.

``pydantic`` models, unchanged shape from the previous implementation -
the frontend's own ``pollAiSoc()`` (``software/frontend/index.html``)
only ever reads ``data.soc``/``data.latency_ms`` from ``GET /soc``, both
still present under the same names. ``ModelStatusResponse`` gained two
fields (``scaler_loaded``, ``sample_count``/``sequence_length``) -
additive, not breaking - because the new 64-sample rolling window makes
"is it loaded" alone insufficient to explain why ``GET /soc`` might
still be returning ``{}`` (model fine, buffer just not full yet, vs.
scaler never loaded at all).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class TelemetryRequest(BaseModel):
    """Raw telemetry submitted for one SOC prediction tick."""

    voltage_v: float
    current_a: float
    temperature_c: float


class SOCResponse(BaseModel):
    """One SOC prediction, plus the inputs and metadata that produced it."""

    soc: float
    unit: str = "%"
    timestamp: str
    model: str
    latency_ms: float
    voltage_v: float
    current_a: float
    temperature_c: float
    power_w: float
    sample_count: int


class ModelStatusResponse(BaseModel):
    """Whether the ONNX model is loaded and ready, for the dashboard's
    "Model status" indicator and for health checks."""

    model_loaded: bool
    model_path: str
    input_name: str | None = None
    providers: list[str] = Field(default_factory=list)
    scaler_loaded: bool = False
    sequence_length: int = 0
    sample_count: int = 0


class ErrorResponse(BaseModel):
    """Uniform error body for every 4xx/5xx this module returns."""

    error: str
    detail: str
