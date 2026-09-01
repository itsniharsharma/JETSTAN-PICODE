"""Request/response schemas for the SOH inference module.

``pydantic`` models, mirroring ``software/soc/schemas.py``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CycleRecord(BaseModel):
    """One full charge/discharge cycle's summary, in
    ``software.soh.config.FEATURE_NAMES`` order (QC, QD, IR, Tmax, Tmin,
    Tavg, chargetime, cycle_number are per-cycle scalars; ``Time`` is
    derived per-timestep from ``charge_duration_s``/``discharge_duration_s``
    - see ``cycle_builder.py``)."""

    qc: float = Field(..., description="Charge capacity for this cycle (Ah).")
    qd: float = Field(..., description="Discharge capacity for this cycle (Ah).")
    ir: float = Field(..., description="Internal resistance for this cycle (Ohm).")
    tmax: float = Field(..., description="Max pack temperature during this cycle (C).")
    tmin: float = Field(..., description="Min pack temperature during this cycle (C).")
    tavg: float = Field(..., description="Mean pack temperature during this cycle (C).")
    chargetime: float = Field(..., description="Total charge duration for this cycle (s).")
    cycle_number: float = Field(..., description="This cycle's ordinal index.")
    charge_duration_s: float = Field(..., description="Charge-phase duration used to build the Time axis (s).")
    discharge_duration_s: float = Field(..., description="Discharge-phase duration used to build the Time axis (s).")


class SOHRequest(BaseModel):
    """The last ``cycles_per_subsample`` cycles, oldest first."""

    cycles: list[CycleRecord]


class SOHResponse(BaseModel):
    """One SOH prediction, plus enough metadata to know how much to trust it."""

    soh: float
    unit: str = "%"
    timestamp: str
    model: str
    latency_ms: float
    is_calibrated: bool
    calibration_detail: str


class ModelStatusResponse(BaseModel):
    """Whether the model is loaded and whether the scaler is real -
    for the dashboard's status indicator and health checks."""

    model_loaded: bool
    model_dir: str
    scaler_calibrated: bool = False
    scaler_detail: str = ""


class ErrorResponse(BaseModel):
    """Uniform error body for every 4xx/5xx this module returns."""

    error: str
    detail: str
