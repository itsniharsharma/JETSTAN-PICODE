"""Configuration for the SOC inference module, read from environment variables.

Mirrors ``software/soh/config.py``'s pattern (env vars via
``software._dotenv.load_config_env``, every tunable has a documented
default). The input contract below was confirmed by directly loading
``jetstan_soc_production.onnx`` with onnxruntime and reading its own
signature (SHA256 also verified against the documented hash), not
guessed:

    input:  name="input",  shape=(batch, 64, 5), dtype=float32
    output: name="soc",    shape=(batch,),       dtype=float32

matching the authoritative model contract exactly:
cycles_per_subsample n/a, SEQUENCE_LENGTH=64, FEATURE_COUNT=5, features
in order [Voltage_measured, Current_measured, Temperature_measured,
current_abs, time_delta_s].

``feature_scaler.npz`` (the mandatory, train-only feature scaler this
model requires) now lives alongside the model at
``software/soc/feature_scaler.npz`` (``_default_scaler_path()`` below) -
see ``scaler.py``'s own docstring for its verified internal structure,
and for what happens if a future replacement scaler is absent or
malformed (a loud, specific ``ScalerLoadError``, never a silent
fallback).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from software._dotenv import load_config_env

load_config_env()

_ENV_MODEL_PATH = "SOC_MODEL_PATH"
_ENV_SCALER_PATH = "SOC_SCALER_PATH"
_ENV_MIN_VOLTAGE_V = "SOC_MIN_VOLTAGE_V"
_ENV_MAX_VOLTAGE_V = "SOC_MAX_VOLTAGE_V"
_ENV_MIN_CURRENT_A = "SOC_MIN_CURRENT_A"
_ENV_MAX_CURRENT_A = "SOC_MAX_CURRENT_A"
_ENV_MIN_TEMP_C = "SOC_MIN_TEMP_C"
_ENV_MAX_TEMP_C = "SOC_MAX_TEMP_C"
_ENV_OUTPUT_SCALE = "SOC_OUTPUT_SCALE"
_ENV_OUTPUT_OFFSET = "SOC_OUTPUT_OFFSET"
_ENV_CLAMP_ENABLED = "SOC_CLAMP_ENABLED"
_ENV_CLAMP_MIN = "SOC_CLAMP_MIN"
_ENV_CLAMP_MAX = "SOC_CLAMP_MAX"

DEFAULT_MIN_VOLTAGE_V = 0.0
DEFAULT_MAX_VOLTAGE_V = 1000.0
DEFAULT_MIN_CURRENT_A = -1000.0
DEFAULT_MAX_CURRENT_A = 1000.0
DEFAULT_MIN_TEMP_C = -40.0
DEFAULT_MAX_TEMP_C = 100.0
# The model's own output is a fraction in [0, 1] (per the authoritative
# contract's "SOC physical bounds: PASS" export check) - x100 is exact
# unit conversion to the dashboard's existing percentage contract, not a
# guessed calibration value the way SOH's identity-scale note has to be
# (see soh/config.py). model output 0.742 -> dashboard 74.2%, per spec.
DEFAULT_OUTPUT_SCALE = 100.0
DEFAULT_OUTPUT_OFFSET = 0.0
DEFAULT_CLAMP_ENABLED = True
DEFAULT_CLAMP_MIN = 0.0
DEFAULT_CLAMP_MAX = 100.0

_PACKAGED_MODEL = ("software.soc", "jetstan_soc_production.onnx")
_PACKAGED_SCALER = ("software.soc", "feature_scaler.npz")
MODEL_INPUT_NAME = "input"
MODEL_OUTPUT_NAME = "soc"
ONNX_PROVIDERS = ("CPUExecutionProvider",)

SEQUENCE_LENGTH = 64
# Order matters: this is exactly the order jetstan_soc_production.onnx's
# input tensor expects, column for column - the authoritative model
# contract, not a rediscovered convention.
FEATURE_NAMES: tuple[str, ...] = (
    "Voltage_measured",
    "Current_measured",
    "Temperature_measured",
    "current_abs",
    "time_delta_s",
)
FEATURE_COUNT = len(FEATURE_NAMES)


def _default_model_path() -> Path:
    package, relative = _PACKAGED_MODEL
    try:
        return Path(str(files(package) / relative))
    except ModuleNotFoundError:
        return Path("/nonexistent/jetstan_soc_production.onnx")


def _default_scaler_path() -> Path:
    package, relative = _PACKAGED_SCALER
    try:
        return Path(str(files(package) / relative))
    except ModuleNotFoundError:
        return Path("/nonexistent/feature_scaler.npz")


@dataclass(frozen=True)
class SOCConfig:
    """Runtime configuration for the SOC inference module."""

    model_path: Path
    scaler_path: Path
    min_voltage_v: float
    max_voltage_v: float
    min_current_a: float
    max_current_a: float
    min_temp_c: float
    max_temp_c: float
    output_scale: float
    output_offset: float
    clamp_enabled: bool
    clamp_min: float
    clamp_max: float

    @classmethod
    def from_env(cls) -> "SOCConfig":
        """Build configuration from environment variables, applying defaults."""
        return cls(
            model_path=Path(os.environ.get(_ENV_MODEL_PATH, str(_default_model_path()))),
            scaler_path=Path(os.environ.get(_ENV_SCALER_PATH, str(_default_scaler_path()))),
            min_voltage_v=float(os.environ.get(_ENV_MIN_VOLTAGE_V, DEFAULT_MIN_VOLTAGE_V)),
            max_voltage_v=float(os.environ.get(_ENV_MAX_VOLTAGE_V, DEFAULT_MAX_VOLTAGE_V)),
            min_current_a=float(os.environ.get(_ENV_MIN_CURRENT_A, DEFAULT_MIN_CURRENT_A)),
            max_current_a=float(os.environ.get(_ENV_MAX_CURRENT_A, DEFAULT_MAX_CURRENT_A)),
            min_temp_c=float(os.environ.get(_ENV_MIN_TEMP_C, DEFAULT_MIN_TEMP_C)),
            max_temp_c=float(os.environ.get(_ENV_MAX_TEMP_C, DEFAULT_MAX_TEMP_C)),
            output_scale=float(os.environ.get(_ENV_OUTPUT_SCALE, DEFAULT_OUTPUT_SCALE)),
            output_offset=float(os.environ.get(_ENV_OUTPUT_OFFSET, DEFAULT_OUTPUT_OFFSET)),
            clamp_enabled=_parse_bool(
                os.environ.get(_ENV_CLAMP_ENABLED), DEFAULT_CLAMP_ENABLED
            ),
            clamp_min=float(os.environ.get(_ENV_CLAMP_MIN, DEFAULT_CLAMP_MIN)),
            clamp_max=float(os.environ.get(_ENV_CLAMP_MAX, DEFAULT_CLAMP_MAX)),
        )


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
