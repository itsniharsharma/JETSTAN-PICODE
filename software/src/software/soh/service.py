"""Transport-agnostic SOH estimation service - mirrors
``software/soc/service.py``'s shape (no FastAPI/MQTT/etc imports here;
``api.py`` is the transport adapter).

Passes RAW (unscaled) cycle tensors straight to ``SOHModel.run()`` -
scaling happens inside ``inference.SoHModel.predict()`` (see
``model.py``'s docstring), using its own verified ``StandardScaler``.
An earlier version of this file pre-scaled tensors here via a separate
``scaler.py``-based transform before calling the model; that step is
gone now that the model wrapper owns scaling end-to-end - keeping both
would mean two independent scaling implementations that could silently
drift apart.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from software.soh.config import SOHConfig
from software.soh.cycle_builder import build_charging_tensor, build_discharging_tensor
from software.soh.exceptions import InferenceError
from software.soh.model import SOHModel
from software.soh.scaler import FeatureScaler, load_scaler
from software.soh.schemas import CycleRecord, ModelStatusResponse, SOHResponse

logger = logging.getLogger(__name__)


class SOHService:
    """Owns the latest SOH prediction for one continuous stream."""

    def __init__(
        self,
        config: SOHConfig | None = None,
        model: SOHModel | None = None,
        scaler: FeatureScaler | None = None,
    ) -> None:
        self._config = config or SOHConfig.from_env()
        self._model = model or SOHModel.instance(self._config)
        self._scaler = scaler or load_scaler(self._config)
        self._lock = threading.Lock()
        self._latest: Optional[SOHResponse] = None

    def estimate_soh(self, cycles: list[CycleRecord]) -> SOHResponse:
        """Run inference on the given cycles (oldest first) and return
        (and cache) the result."""
        start = time.perf_counter()

        charging = build_charging_tensor(cycles)
        discharging = build_discharging_tensor(cycles)

        try:
            raw_soh = self._model.run(charging, discharging)
        except InferenceError:
            logger.exception("SOH inference failed.")
            raise

        scaled_soh = raw_soh * self._config.output_scale + self._config.output_offset
        final_soh = scaled_soh
        if self._config.clamp_enabled:
            final_soh = max(self._config.clamp_min, min(self._config.clamp_max, scaled_soh))

        latency_ms = (time.perf_counter() - start) * 1000.0
        logger.info(
            "SOH prediction: raw=%.4f scaled=%.4f final=%.2f latency=%.2fms calibrated=%s",
            raw_soh, scaled_soh, final_soh, latency_ms, self._scaler.is_calibrated,
        )

        response = SOHResponse(
            soh=round(final_soh, 2),
            unit="%",
            timestamp=datetime.now(timezone.utc).isoformat(),
            model="OptiCNN-SLSTM",
            latency_ms=round(latency_ms, 3),
            is_calibrated=self._scaler.is_calibrated,
            calibration_detail=self._scaler.detail,
        )
        with self._lock:
            self._latest = response
        return response

    def get_latest(self) -> Optional[SOHResponse]:
        with self._lock:
            return self._latest

    def model_status(self) -> ModelStatusResponse:
        config = SOHConfig.from_env()
        if not SOHModel.is_loaded():
            return ModelStatusResponse(model_loaded=False, model_dir=str(config.model_dir))
        model = SOHModel.instance(config)
        return ModelStatusResponse(
            model_loaded=True,
            model_dir=str(model.model_dir),
            scaler_calibrated=self._scaler.is_calibrated,
            scaler_detail=self._scaler.detail,
        )


_service: Optional[SOHService] = None
_service_lock = threading.Lock()


def get_service() -> SOHService:
    """The process-wide service singleton."""
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = SOHService()
    return _service


def reset_service_singleton() -> None:
    """Drop the cached service - test-only, for a clean slate per test."""
    global _service
    with _service_lock:
        _service = None
