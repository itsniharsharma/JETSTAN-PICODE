"""Structured exceptions for the SOC inference module.

One subclass per real failure mode - unchanged convention from the
previous (single-shot XGBoost) SOC implementation. Two new cases exist
specifically because the production model
(``jetstan_soc_production.onnx``) is a 64-timestep sequence model, not a
single-reading one:

- :class:`InsufficientHistoryError` - fewer than
  ``config.SEQUENCE_LENGTH`` valid samples have arrived yet. Not an
  error in the "something is broken" sense - it's the expected state
  for the first ~64 telemetry ticks after startup - but it IS distinct
  from a genuinely invalid reading, so callers (``api.py``,
  ``test/server.py``'s broad ``except SOCError``) can tell the two apart
  if they ever need to.
- :class:`ScalerLoadError` - the model was trained with a specific
  feature scaler (``feature_scaler.npz``) and must not run without it
  (see ``scaler.py``'s own docstring for why this is NOT best-effort the
  way ``software.soh.scaler`` is - that module's identity fallback exists
  because SOH's own calibration gap was already disclosed/tolerated;
  SOC's production contract explicitly forbids inventing scaling values).
"""

from __future__ import annotations


class SOCError(RuntimeError):
    """Base class for all SOC module errors."""


class InvalidTelemetryError(SOCError):
    """Telemetry input failed validation (missing, NaN, inf, or out of range)."""


class InsufficientHistoryError(SOCError):
    """Fewer than SEQUENCE_LENGTH valid samples have accumulated yet."""


class ModelLoadError(SOCError):
    """The ONNX model file could not be loaded."""


class ScalerLoadError(SOCError):
    """``feature_scaler.npz`` could not be loaded - mandatory, unlike SOH's
    scaler. Inference must not proceed without it."""


class InferenceError(SOCError):
    """ONNX Runtime inference failed, or returned an unexpected shape."""
