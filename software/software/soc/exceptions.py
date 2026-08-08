"""Structured exceptions for the SOC inference module.

Mirrors ``software/arduino_updates/exceptions.py``'s convention: one
subclass per real failure mode, so callers and logs are specific about
what went wrong instead of string-matching a generic error.
"""

from __future__ import annotations


class SOCError(RuntimeError):
    """Base class for all SOC module errors."""


class InvalidTelemetryError(SOCError):
    """Telemetry input failed validation (missing, NaN, inf, or out of range)."""


class ModelLoadError(SOCError):
    """The ONNX model file could not be loaded."""


class InferenceError(SOCError):
    """ONNX Runtime inference failed, or returned an unexpected shape."""
