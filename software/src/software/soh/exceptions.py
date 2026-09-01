"""Structured exceptions for the SOH inference module.

Mirrors ``software/soc/exceptions.py``'s convention: one subclass per
real failure mode.
"""

from __future__ import annotations


class SOHError(RuntimeError):
    """Base class for all SOH module errors."""


class InvalidCycleDataError(SOHError):
    """Cycle input failed validation (wrong shape, missing, NaN, or inf)."""


class ModelLoadError(SOHError):
    """The model (weights/config/scaler) could not be loaded."""


class ScalerUnavailableError(SOHError):
    """``feature_scaler.pkl`` could not be loaded - see scaler.py.

    Status-reporting only: actual inference no longer depends on this
    (see model.py's docstring) - ``inference.SoHModel`` loads and applies
    its own scaler internally, verified working. This exception only
    ever surfaces from ``scaler.py``'s independent status check used by
    ``GET /soh/status``.
    """


class InferenceError(SOHError):
    """Inference itself failed, or returned an unexpected shape."""
