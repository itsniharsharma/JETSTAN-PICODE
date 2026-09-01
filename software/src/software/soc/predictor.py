"""The public SOC prediction interface: raw telemetry in, a predicted
SOC out - the rolling 64-sample window, scaling, and inference all
composed behind one call.

``SOCPredictor.predict(voltage, current, temperature)`` is deliberately
the entire public surface most callers need - same shape as the previous
implementation. What changed internally: ``features.FeatureEngineer``
(dv/di + rolling means, an 8-feature vector for the old single-shot
XGBoost model) is gone, replaced by ``sequence_buffer.SequenceBuffer``
(a raw 64x5 temporal window for the new sequence model) - see that
module's own docstring for why nothing existing could be reused instead
of built fresh.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from software.soc.config import SEQUENCE_LENGTH, SOCConfig
from software.soc.exceptions import InferenceError, InsufficientHistoryError, InvalidTelemetryError
from software.soc.model import ONNXModel
from software.soc.scaler import FeatureScaler, load_scaler
from software.soc.sequence_buffer import SequenceBuffer
from software.soc.telemetry import validate_telemetry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PredictionResult:
    """One prediction, with enough detail for both API responses and diagnostics."""

    soc: float
    soc_raw: float
    latency_ms: float
    voltage_v: float
    current_a: float
    temperature_c: float
    model_name: str
    sample_count: int


class SOCPredictor:
    """Composes the rolling window, feature scaling, and model inference
    behind a simple interface."""

    def __init__(
        self,
        config: SOCConfig | None = None,
        model: ONNXModel | None = None,
        scaler: FeatureScaler | None = None,
        buffer: SequenceBuffer | None = None,
    ) -> None:
        self._config = config or SOCConfig.from_env()
        self._model = model or ONNXModel.instance(self._config)
        self._scaler = scaler or load_scaler(self._config)
        self._buffer = buffer or SequenceBuffer(SEQUENCE_LENGTH)

    @property
    def sample_count(self) -> int:
        """How many valid samples the rolling window currently holds -
        for status reporting (see service.py's model_status())."""
        return self._buffer.sample_count

    def predict(self, voltage_v: float, current_a: float, temperature_c: float) -> PredictionResult:
        """Validate telemetry, push it into the rolling window, and - once
        the window is full - return the predicted SOC.

        Raises :class:`~software.soc.exceptions.InvalidTelemetryError` on
        bad input (never pushed into the window - see
        ``sequence_buffer.py``'s own docstring on why that's what keeps
        malformed samples out of inference), or
        :class:`~software.soc.exceptions.InsufficientHistoryError` if
        fewer than :data:`~software.soc.config.SEQUENCE_LENGTH` valid
        samples have accumulated yet, or
        :class:`~software.soc.exceptions.InferenceError` if ONNX Runtime
        itself fails - all logged before re-raising (the service layer
        decides what to do with them - see ``service.py``).
        """
        start = time.perf_counter()

        try:
            sample = validate_telemetry(voltage_v, current_a, temperature_c, self._config)
        except InvalidTelemetryError:
            logger.warning(
                "Rejected invalid telemetry: voltage_v=%r current_a=%r temperature_c=%r",
                voltage_v, current_a, temperature_c,
            )
            raise

        self._buffer.push(sample, time.time())

        try:
            sequence = self._buffer.as_sequence()
        except InsufficientHistoryError:
            logger.info(
                "SOC inference deferred: %d/%d samples accumulated.",
                self._buffer.sample_count, SEQUENCE_LENGTH,
            )
            raise

        scaled_sequence = [self._scaler.transform(row) for row in sequence]

        try:
            raw_soc = self._model.run(scaled_sequence)
        except InferenceError:
            logger.exception("ONNX inference failed for the current 64-sample window.")
            raise

        final_soc = raw_soc * self._config.output_scale + self._config.output_offset
        if self._config.clamp_enabled:
            final_soc = max(self._config.clamp_min, min(self._config.clamp_max, final_soc))

        latency_ms = (time.perf_counter() - start) * 1000.0
        logger.info(
            "SOC prediction: raw=%.4f final=%.2f latency=%.2fms",
            raw_soc, final_soc, latency_ms,
        )

        return PredictionResult(
            soc=round(final_soc, 2),
            soc_raw=raw_soc,
            latency_ms=round(latency_ms, 3),
            voltage_v=sample.voltage_v,
            current_a=sample.current_a,
            temperature_c=sample.temperature_c,
            model_name=self._model.model_path.name,
            sample_count=self._buffer.sample_count,
        )
