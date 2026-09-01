"""Loads ``feature_scaler.pkl`` (a fitted ``sklearn.preprocessing.StandardScaler``)
for status-reporting purposes.

This is NOT used in the actual inference path - ``inference.SoHModel``
(see ``model.py``) loads and applies its own scaler internally, and that
is the code path actually verified end-to-end on CPU. This module exists
so ``GET /soh/status`` can report whether the scaler artifact itself is
independently loadable, without needing to reach into the (possibly not
yet constructed) model singleton to find out.

Loading is best-effort: :func:`load_scaler` returns a
:class:`FeatureScaler` either way, falling back to a clearly-labeled
identity transform if the real artifact can't be read, rather than
raising - a broken calibration artifact must not prevent the rest of the
dashboard from working.
"""

from __future__ import annotations

import logging
import pickle
from dataclasses import dataclass

from software.soh.config import FEATURE_COUNT, SOHConfig
from software.soh.exceptions import ScalerUnavailableError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeatureScaler:
    """A per-feature ``(value - mean) / scale`` transform, real or identity."""

    mean: tuple[float, ...]
    scale: tuple[float, ...]
    is_calibrated: bool
    detail: str

    def transform(self, values: list[float]) -> list[float]:
        if len(values) != len(self.mean):
            raise ScalerUnavailableError(
                f"Expected {len(self.mean)} feature values, got {len(values)}."
            )
        return [
            (value - mean) / scale if scale != 0 else value - mean
            for value, mean, scale in zip(values, self.mean, self.scale)
        ]


def _identity_scaler(detail: str) -> FeatureScaler:
    return FeatureScaler(
        mean=(0.0,) * FEATURE_COUNT,
        scale=(1.0,) * FEATURE_COUNT,
        is_calibrated=False,
        detail=detail,
    )


def load_scaler(config: SOHConfig | None = None) -> FeatureScaler:
    """Load the real fitted scaler if possible, else a clearly-labeled
    identity fallback. Never raises."""
    config = config or SOHConfig.from_env()

    if not config.scaler_path.is_file():
        detail = f"scaler file not found at {config.scaler_path}"
        logger.warning("SOH feature scaler unavailable (%s).", detail)
        return _identity_scaler(detail)

    try:
        with config.scaler_path.open("rb") as f:
            raw_scaler = pickle.load(f)
    except Exception as exc:  # noqa: BLE001 - any unpickling failure is the same story here
        detail = f"failed to unpickle {config.scaler_path}: {exc}"
        logger.warning("SOH feature scaler unavailable (%s).", detail)
        return _identity_scaler(detail)

    mean = tuple(float(v) for v in raw_scaler.mean_)
    scale = tuple(float(v) for v in raw_scaler.scale_)
    if len(mean) != FEATURE_COUNT or len(scale) != FEATURE_COUNT:
        detail = f"scaler has {len(mean)} features, expected {FEATURE_COUNT}"
        logger.warning("SOH feature scaler unavailable (%s).", detail)
        return _identity_scaler(detail)

    logger.info("SOH feature scaler loaded from %s.", config.scaler_path)
    return FeatureScaler(mean=mean, scale=scale, is_calibrated=True, detail="loaded")
