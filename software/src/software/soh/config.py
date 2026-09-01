"""Configuration for the SOH inference module, read from environment variables.

Mirrors ``software/soc/config.py``'s pattern (env vars via
``software._dotenv.load_config_env``, every tunable has a documented
default). The input contract below was confirmed by direct inspection
of the verified deployment package (``JETSTAN_SOH_INTEGRATION.md``,
``deployment_manifest.json``, ``jetstan_soh_contract.json``, all in
``software/soh/``), not guessed:

    charging_input:    shape (1, 3, 582, 9), dtype float32
    discharging_input: shape (1, 3, 179, 9), dtype float32
    output "soh":       a float in roughly [0.0, 1.0] - see
                        model_config.json's own "target" field

matching ``model_config.json``'s own declared ``cycles_per_subsample=3``,
``charge_length=582``, ``discharge_length=179``, and 9-entry ``features``
list exactly. One open question this file does NOT resolve: whether all
9 named features vary per-timestep within a cycle or are per-cycle
scalars broadcast across the sequence - see ``cycle_builder.py``'s
module docstring for the explicit, disclosed assumption this module
makes about that.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from software._dotenv import load_config_env

load_config_env()

_ENV_MODEL_DIR = "SOH_MODEL_DIR"
_ENV_SCALER_PATH = "SOH_SCALER_PATH"
_ENV_OUTPUT_SCALE = "SOH_OUTPUT_SCALE"
_ENV_OUTPUT_OFFSET = "SOH_OUTPUT_OFFSET"
_ENV_CLAMP_ENABLED = "SOH_CLAMP_ENABLED"
_ENV_CLAMP_MIN = "SOH_CLAMP_MIN"
_ENV_CLAMP_MAX = "SOH_CLAMP_MAX"

_SOH_PACKAGE = "software.soh"

# The verified deployment package (see this file's own docstring) ships
# weights/scaler/config as siblings directly inside software/soh/ - NOT
# in a nested "saved_model" subdirectory (an earlier, now-retired
# TensorFlow SavedModel export used to live there; see model.py's
# docstring for why that approach was abandoned). inference.SoHModel's
# own constructor expects exactly this flat layout: one directory
# containing WEIGHTS_FILE, SCALER_FILE, and CONFIG_FILE together.
WEIGHTS_FILENAME = "OptiCNN_SLSTM_B0005.weights.h5"
SCALER_FILENAME = "feature_scaler.pkl"
MODEL_CONFIG_FILENAME = "model_config.json"

CYCLES_PER_SUBSAMPLE = 3
CHARGE_LENGTH = 582
DISCHARGE_LENGTH = 179
FEATURE_NAMES: tuple[str, ...] = (
    "QC",
    "QD",
    "IR",
    "Tmax",
    "Tmin",
    "Tavg",
    "chargetime",
    "cycle_number",
    "Time",
)
FEATURE_COUNT = len(FEATURE_NAMES)

# The model's own target is "capacity / initial_capacity" (a fraction,
# ~1.0 at a fresh pack) - see model_config.json's own "target" field.
# Scale/offset convert that fraction into the dashboard's 0-100% figure;
# identity-scaled-by-100 is the honest default (a fraction times 100 IS
# a percentage), not a guess requiring calibration data.
DEFAULT_OUTPUT_SCALE = 100.0
DEFAULT_OUTPUT_OFFSET = 0.0
DEFAULT_CLAMP_ENABLED = True
DEFAULT_CLAMP_MIN = 0.0
DEFAULT_CLAMP_MAX = 100.0


def _default_model_dir() -> Path:
    """The directory containing the deployment package's own three
    artifact files - the whole software.soh package directory itself."""
    try:
        return Path(str(files(_SOH_PACKAGE)))
    except ModuleNotFoundError:
        return Path("/nonexistent/software-soh")


def _default_scaler_path() -> Path:
    try:
        return Path(str(files(_SOH_PACKAGE) / SCALER_FILENAME))
    except ModuleNotFoundError:
        return Path("/nonexistent/feature_scaler.pkl")


@dataclass(frozen=True)
class SOHConfig:
    """Runtime configuration for the SOH inference module."""

    model_dir: Path
    scaler_path: Path
    output_scale: float
    output_offset: float
    clamp_enabled: bool
    clamp_min: float
    clamp_max: float

    @classmethod
    def from_env(cls) -> "SOHConfig":
        return cls(
            model_dir=Path(os.environ.get(_ENV_MODEL_DIR, str(_default_model_dir()))),
            scaler_path=Path(os.environ.get(_ENV_SCALER_PATH, str(_default_scaler_path()))),
            output_scale=float(os.environ.get(_ENV_OUTPUT_SCALE, DEFAULT_OUTPUT_SCALE)),
            output_offset=float(os.environ.get(_ENV_OUTPUT_OFFSET, DEFAULT_OUTPUT_OFFSET)),
            clamp_enabled=_parse_bool(os.environ.get(_ENV_CLAMP_ENABLED), DEFAULT_CLAMP_ENABLED),
            clamp_min=float(os.environ.get(_ENV_CLAMP_MIN, DEFAULT_CLAMP_MIN)),
            clamp_max=float(os.environ.get(_ENV_CLAMP_MAX, DEFAULT_CLAMP_MAX)),
        )


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
