"""Configuration for the SOC inference module, read from environment variables.

Mirrors ``software/arduino_updates/config.py``'s pattern: every tunable
has a documented default, real environment variables always win, and
``.env`` is loaded automatically for local development (a no-op in
production, where systemd's ``EnvironmentFile=`` already populates the
environment).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from dotenv import load_dotenv

# Explicit path (software/.env), not a bare load_dotenv() relying on
# upward search from cwd - see arduino_updates/config.py's comment for
# why (this module is likewise three levels under the software/ project
# root regardless of the calling process's cwd).
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

_ENV_MODEL_PATH = "SOC_MODEL_PATH"
_ENV_ROLLING_WINDOW_SIZE = "SOC_ROLLING_WINDOW_SIZE"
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
_ENV_FEATURE_MEANS = "SOC_FEATURE_MEANS"
_ENV_FEATURE_STDS = "SOC_FEATURE_STDS"

DEFAULT_ROLLING_WINDOW_SIZE = 10
DEFAULT_MIN_VOLTAGE_V = 0.0
DEFAULT_MAX_VOLTAGE_V = 1000.0
DEFAULT_MIN_CURRENT_A = -1000.0
DEFAULT_MAX_CURRENT_A = 1000.0
DEFAULT_MIN_TEMP_C = -40.0
DEFAULT_MAX_TEMP_C = 100.0
# Identity by default - see config.py's module docstring in README.md
# ("Calibrating the output") for why this is deliberately NOT guessed.
DEFAULT_OUTPUT_SCALE = 1.0
DEFAULT_OUTPUT_OFFSET = 0.0
DEFAULT_CLAMP_ENABLED = True
DEFAULT_CLAMP_MIN = 0.0
DEFAULT_CLAMP_MAX = 100.0
# Identity by default (mean=0, std=1 -> no-op) for the same reason as
# the output scale/offset above: a diagnostic sweep of xgboost_soc.onnx
# showed it only has learned tree splits in roughly a [-5, +5] range per
# feature - real physical readings (380V, 12.5A, ...) land far outside
# that and hit a flat boundary leaf. That's strong evidence the model
# was trained on standardized features, but the exact per-feature
# mean/std used isn't recoverable from the ONNX file itself - see
# README.md's "Calibrating the input" section.
DEFAULT_FEATURE_MEAN = 0.0
DEFAULT_FEATURE_STD = 1.0

_PACKAGED_MODEL = ("software.soc", "xgboost_soc.onnx")
MODEL_INPUT_NAME = "input"
ONNX_PROVIDERS = ("CPUExecutionProvider",)
# Matches features.FEATURE_NAMES's length - not imported from there to
# keep config.py a leaf module; features.py itself asserts the two stay
# in sync (see its own tests).
FEATURE_COUNT = 8


def _default_model_path() -> Path:
    """Resolve the packaged ONNX model as a real filesystem path.

    Mirrors ``arduino_updates/config.py``'s ``_default_firmware_source``:
    only meaningful for a normal pip/pipx install (extracted to disk),
    which is the only way this project is ever deployed. Falls back to a
    path that simply won't exist if the package can't be resolved, so
    ``model.py``'s own existence check raises a clear
    :class:`~software.soc.exceptions.ModelLoadError` at actual use time
    instead of failing config loading itself over it.
    """
    package, relative = _PACKAGED_MODEL
    try:
        return Path(str(files(package) / relative))
    except ModuleNotFoundError:
        return Path("/nonexistent/xgboost_soc.onnx")


@dataclass(frozen=True)
class SOCConfig:
    """Runtime configuration for the SOC inference module."""

    model_path: Path
    rolling_window_size: int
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
    # Per-feature (voltage_v, current_a, temperature_c, power_w, dv, di,
    # voltage_mean, current_mean) standardization: (value - mean) / std,
    # applied right before inference - see the DEFAULT_FEATURE_* comment
    # above for why identity is the default rather than a guess.
    feature_means: tuple[float, ...]
    feature_stds: tuple[float, ...]

    @classmethod
    def from_env(cls) -> "SOCConfig":
        """Build configuration from environment variables, applying defaults."""
        return cls(
            model_path=Path(os.environ.get(_ENV_MODEL_PATH, str(_default_model_path()))),
            rolling_window_size=int(
                os.environ.get(_ENV_ROLLING_WINDOW_SIZE, DEFAULT_ROLLING_WINDOW_SIZE)
            ),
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
            feature_means=_parse_float_tuple(
                os.environ.get(_ENV_FEATURE_MEANS), DEFAULT_FEATURE_MEAN
            ),
            feature_stds=_parse_float_tuple(
                os.environ.get(_ENV_FEATURE_STDS), DEFAULT_FEATURE_STD
            ),
        )


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_float_tuple(value: str | None, default: float) -> tuple[float, ...]:
    """Parse a comma-separated list of exactly ``FEATURE_COUNT`` floats,
    in ``features.FEATURE_NAMES`` order. Unset/empty -> all ``default``.
    """
    if value is None or value.strip() == "":
        return (default,) * FEATURE_COUNT
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != FEATURE_COUNT:
        raise ValueError(
            f"Expected {FEATURE_COUNT} comma-separated values, got {len(parts)}: {value!r}"
        )
    return tuple(float(p) for p in parts)
