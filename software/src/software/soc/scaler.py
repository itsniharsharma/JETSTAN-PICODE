"""Loads ``feature_scaler.npz`` - the train-only feature scaler
``jetstan_soc_production.onnx`` was trained against.

**This is deliberately NOT best-effort**, unlike
``software.soh.scaler``'s identity fallback. The integration brief is
explicit: "DO NOT fit a new scaler in the software. DO NOT normalize
using arbitrary min/max values." SOH's fallback exists because that
module's calibration gap was already disclosed and tolerated; here,
running the model on unscaled (or wrongly-scaled) input would produce a
plausible-looking but silently wrong SOC number, which is exactly what
this module must never do. If the scaler can't be loaded correctly,
:func:`load_scaler` raises - it does not return a usable-but-uncalibrated
:class:`FeatureScaler` the way SOH's does.

**Real file, inspected**: ``feature_scaler.npz`` is now present and was
loaded directly with ``numpy.load`` to confirm its actual structure
before this loader was written against it (not assumed) - it contains
``mean`` and ``scale`` arrays, shape ``(5,)`` each (a ``StandardScaler``
export), plus a ``features`` array naming each column:
``['Voltage_measured', 'Current_measured', 'Temperature_measured',
'current_abs', 'time_delta_s']`` - exactly matching
``config.FEATURE_NAMES``, in the same order. That ``features`` array is
cross-checked below against ``FEATURE_NAMES`` on every load, so a future
scaler file with the columns silently reordered or renamed fails loudly
here rather than producing a plausible-looking wrong SOC. The ``min``/
``max`` branch is kept as a defensive fallback for a differently-exported
scaler, not because the real file uses it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from software.soc.config import FEATURE_COUNT, FEATURE_NAMES, SOCConfig
from software.soc.exceptions import ScalerLoadError

logger = logging.getLogger(__name__)

_STANDARD_SCALER_KEYS = ("mean", "scale")
_MINMAX_SCALER_KEYS = ("min", "max")


@dataclass(frozen=True)
class FeatureScaler:
    """A per-feature ``(value - mean) / scale`` transform, loaded once
    from the real training-time scaler - never fit or guessed here."""

    mean: tuple[float, ...]
    scale: tuple[float, ...]
    source_keys: str

    def transform(self, values: list[float]) -> list[float]:
        if len(values) != len(self.mean):
            raise ScalerLoadError(
                f"Expected {len(self.mean)} feature values, got {len(values)}."
            )
        return [
            (value - mean) / scale if scale != 0 else value - mean
            for value, mean, scale in zip(values, self.mean, self.scale)
        ]


def load_scaler(config: SOCConfig | None = None) -> FeatureScaler:
    """Load the mandatory feature scaler. Always raises
    :class:`~software.soc.exceptions.ScalerLoadError` rather than
    returning a fallback if it's missing or malformed - see this
    module's own docstring for why."""
    config = config or SOCConfig.from_env()

    if not config.scaler_path.is_file():
        raise ScalerLoadError(
            f"feature_scaler.npz not found at {config.scaler_path}. This file is "
            "mandatory (the production model requires the exact train-time scaler) "
            "and is not present in this repository - it must be supplied and placed "
            "at that path (or pointed to via SOC_SCALER_PATH) before SOC inference "
            "can run. Not substituting an identity/arbitrary scaler - see this "
            "module's own docstring."
        )

    try:
        with np.load(config.scaler_path, allow_pickle=True) as data:
            available_keys = set(data.files)
            if set(_STANDARD_SCALER_KEYS).issubset(available_keys):
                mean = np.asarray(data["mean"], dtype=np.float64).reshape(-1)
                scale = np.asarray(data["scale"], dtype=np.float64).reshape(-1)
                source_keys = "mean/scale"
            elif set(_MINMAX_SCALER_KEYS).issubset(available_keys):
                data_min = np.asarray(data["min"], dtype=np.float64).reshape(-1)
                data_max = np.asarray(data["max"], dtype=np.float64).reshape(-1)
                mean = data_min
                scale = data_max - data_min
                source_keys = "min/max"
            else:
                raise ScalerLoadError(
                    f"{config.scaler_path} does not contain recognized scaler arrays. "
                    f"Found keys: {sorted(available_keys)!r}; expected either "
                    f"{_STANDARD_SCALER_KEYS!r} or {_MINMAX_SCALER_KEYS!r}. Update "
                    "software/soc/scaler.py's accepted key names to match the real "
                    "file rather than guessing further."
                )

            if "features" in available_keys:
                stored_features = tuple(str(name) for name in data["features"].reshape(-1).tolist())
                if stored_features != FEATURE_NAMES:
                    raise ScalerLoadError(
                        f"{config.scaler_path}'s 'features' array {stored_features!r} does not "
                        f"match the model's expected feature order {FEATURE_NAMES!r}. Refusing to "
                        "use a scaler whose columns don't provably line up with the model input - "
                        "this would silently scale the wrong feature with the wrong stats."
                    )
    except ScalerLoadError:
        raise
    except Exception as exc:  # noqa: BLE001 - any load failure is the same story here
        raise ScalerLoadError(f"Failed to load {config.scaler_path}: {exc}") from exc

    if mean.shape[0] != FEATURE_COUNT or scale.shape[0] != FEATURE_COUNT:
        raise ScalerLoadError(
            f"{config.scaler_path} has {mean.shape[0]} features, expected {FEATURE_COUNT} "
            f"(FEATURE_NAMES={FEATURE_COUNT})."
        )

    logger.info("SOC feature scaler loaded from %s (%s).", config.scaler_path, source_keys)
    return FeatureScaler(mean=tuple(mean.tolist()), scale=tuple(scale.tolist()), source_keys=source_keys)
