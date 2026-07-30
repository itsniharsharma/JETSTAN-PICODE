"""The public SOC prediction interface: raw telemetry in, a predicted
SOC out - every derived feature generated internally in between.

``SOCPredictor.predict(voltage, current, temperature)`` is deliberately
the entire public surface most callers need; it composes
``telemetry.validate_telemetry`` (input safety),
``features.FeatureEngineer`` (derived features + rolling state), and
``model.ONNXModel`` (inference) into one call.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from software.soc.config import SOCConfig
from software.soc.exceptions import InferenceError, InvalidTelemetryError
from software.soc.features import FeatureEngineer, FeatureVector
from software.soc.model import ONNXModel
from software.soc.telemetry import validate_telemetry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PredictionResult:
    """One prediction, with enough detail for both API responses and diagnostics."""

    soc: float
    soc_raw: float
    latency_ms: float
    features: FeatureVector
    model_name: str


class SOCPredictor:
    """Composes feature engineering and model inference behind a simple interface."""

    def __init__(
        self,
        config: SOCConfig | None = None,
        model: ONNXModel | None = None,
        feature_engineer: FeatureEngineer | None = None,
    ) -> None:
        self._config = config or SOCConfig.from_env()
        self._model = model or ONNXModel.instance(self._config)
        self._feature_engineer = feature_engineer or FeatureEngineer(
            self._config.rolling_window_size
        )

    def predict(self, voltage_v: float, current_a: float, temperature_c: float) -> PredictionResult:
        """Validate telemetry, compute features, and return the predicted SOC.

        Raises :class:`~software.soc.exceptions.InvalidTelemetryError` on
        bad input, or :class:`~software.soc.exceptions.InferenceError` if
        ONNX Runtime itself fails - both are logged before re-raising, so
        every rejected/failed prediction leaves a trace even though this
        method doesn't swallow the error itself (that's the service
        layer's job - see ``service.py``).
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

        features = self._feature_engineer.transform(sample)
        model_input = _standardize(
            features.as_list(), self._config.feature_means, self._config.feature_stds
        )

        try:
            raw_soc = self._model.run(model_input)
        except InferenceError:
            logger.exception("ONNX inference failed for scaled_features=%s", model_input)
            raise

        scaled_soc = raw_soc * self._config.output_scale + self._config.output_offset
        final_soc = scaled_soc
        if self._config.clamp_enabled:
            final_soc = max(self._config.clamp_min, min(self._config.clamp_max, scaled_soc))

        latency_ms = (time.perf_counter() - start) * 1000.0
        logger.info(
            "SOC prediction: raw=%.4f scaled=%.4f final=%.2f latency=%.2fms",
            raw_soc, scaled_soc, final_soc, latency_ms,
        )

        return PredictionResult(
            soc=round(final_soc, 2),
            soc_raw=raw_soc,
            latency_ms=round(latency_ms, 3),
            features=features,
            model_name=self._model.model_path.name,
        )


def _standardize(
    values: list[float], means: tuple[float, ...], stds: tuple[float, ...]
) -> list[float]:
    """``(value - mean) / std`` per feature - identity when means/stds are
    left at their defaults (0/1). See config.py's ``DEFAULT_FEATURE_*``
    comment for why this exists: a diagnostic sweep of xgboost_soc.onnx
    showed it only has learned tree splits in roughly [-5, +5] per raw
    feature, strong evidence it was trained on standardized inputs - this
    is where you plug in the real per-feature mean/std once you have them
    (SOC_FEATURE_MEANS / SOC_FEATURE_STDS)."""
    return [
        (value - mean) / std if std != 0 else value - mean
        for value, mean, std in zip(values, means, stds)
    ]
