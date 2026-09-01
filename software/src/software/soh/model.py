"""Loads the verified SOH deployment package exactly once and keeps it
warm in memory - a thin wrapper around ``inference.py`` (this same
package), not a reimplementation of it.

**Why a wrapper, and why this replaced an earlier approach**: an earlier
version of this module loaded a frozen TensorFlow SavedModel export via
``tf.saved_model.load()`` and invoked its ``serving_default`` signature
directly. That signature's LSTM layers had been traced with a
GPU-fused ``CudnnRNNV3`` op baked in with no CPU fallback (confirmed via
direct GraphDef inspection, and independently corroborated by a
``tf2onnx`` conversion attempt finding the same op) - the concrete
function simply could not execute on any machine without an NVIDIA
GPU+cuDNN, including this project's own dev machines and the Raspberry
Pi target.

``inference.py``'s ``SoHModel`` avoids that failure mode entirely: it
rebuilds the trained architecture as live Keras layers
(``build_model()``) and loads trained weights into it
(``OptiCNN_SLSTM_B0005.weights.h5``) rather than replaying a frozen,
possibly device-specialized graph. A live Keras model resolves its LSTM
implementation (cuDNN vs portable) at *call* time based on the actual
device present, not at a different machine's export time. Verified
directly on this project's CPU-only dev environment: 319,997 params
(matches ``deployment_manifest.json``), three repeated inference calls
returning identical output, no ``CudnnRNNV3`` error of any kind.

``SOHModel`` here keeps exactly the same public singleton API the rest
of this package (``service.py``) already depends on - only the internals
changed.
"""

from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
import threading

from software.soh.config import SOHConfig
from software.soh.exceptions import InferenceError, InvalidCycleDataError, ModelLoadError

logger = logging.getLogger(__name__)

# Exact pins - matches pyproject.toml's `soh` extra. Duplicated here for
# the same self-heal reason software/soc/model.py duplicates its own
# numpy/onnxruntime pins: an already-running process only ever picks up
# new dependencies via a fresh install, not a `pip install --no-deps`
# OTA push.
_TENSORFLOW_REQUIREMENT = "tensorflow-cpu==2.21.0"
_SCIKIT_LEARN_REQUIREMENT = "scikit-learn==1.9.0"
_INSTALL_TIMEOUT_SECONDS = 900  # tensorflow-cpu is a large download; see jetstan-agent's own 900s precedent


def _ensure_soh_dependencies_installed() -> None:
    """tensorflow (to build/run the Keras model) and scikit-learn (to
    unpickle the shipped StandardScaler - inference.py's SoHModel does
    this internally) are both required; neither is a core dependency of
    this package (see pyproject.toml's `soh` extra docstring)."""
    missing = [
        requirement
        for module_name, requirement in (
            ("tensorflow", _TENSORFLOW_REQUIREMENT),
            ("sklearn", _SCIKIT_LEARN_REQUIREMENT),
        )
        if importlib.util.find_spec(module_name) is None
    ]
    if not missing:
        return

    logger.info("Installing missing SOH dependencies: %s", missing)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-input", *missing],
            capture_output=True,
            text=True,
            timeout=_INSTALL_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ModelLoadError(
            f"pip install {missing} did not finish within {_INSTALL_TIMEOUT_SECONDS}s."
        ) from exc

    if result.returncode != 0:
        raise ModelLoadError(f"pip install {missing} failed: {result.stderr.strip()}")
    importlib.invalidate_caches()
    logger.info("SOH dependencies installed successfully.")


class SOHModel:
    """A loaded SOH model (architecture + weights + scaler), ready to
    run inference.

    Construct via :meth:`instance`, not directly - direct construction
    (``SOHModel(config)``) is still available for tests that want an
    isolated instance.
    """

    _instance: "SOHModel | None" = None
    _instance_lock = threading.Lock()

    def __init__(self, config: SOHConfig) -> None:
        if not config.model_dir.is_dir():
            raise ModelLoadError(f"SOH deployment package not found at {config.model_dir}.")

        try:
            from software.soh import inference
        except ImportError:
            _ensure_soh_dependencies_installed()
            from software.soh import inference

        try:
            self._impl = inference.SoHModel(str(config.model_dir))
        except FileNotFoundError as exc:
            raise ModelLoadError(f"SOH deployment artifact missing: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - wrap whatever tensorflow/keras raises
            raise ModelLoadError(f"Failed to load SOH model: {exc}") from exc

        self.model_dir = config.model_dir
        logger.info("SOH model loaded: %s (%d params)", config.model_dir, self._impl.model.count_params())

    @classmethod
    def instance(cls, config: SOHConfig | None = None) -> "SOHModel":
        """Return the process-wide singleton, loading it on first call."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls(config or SOHConfig.from_env())
        return cls._instance

    @classmethod
    def is_loaded(cls) -> bool:
        return cls._instance is not None

    @classmethod
    def reset_singleton(cls) -> None:
        """Drop the cached instance - test-only, so each test gets a
        clean slate instead of leaking a loaded model across tests."""
        with cls._instance_lock:
            cls._instance = None

    def run(self, charging_array: list, discharging_array: list) -> float:
        """Run inference on one (cycles, 582, 9) charge window and one
        (cycles, 179, 9) discharge window (raw, NOT pre-scaled -
        ``inference.SoHModel.predict`` applies its own verified
        ``StandardScaler`` internally), and return the raw SOH fraction
        (~1.0 for a fresh pack, per model_config.json's own
        ``target = capacity / initial_capacity``).
        """
        try:
            return self._impl.predict(charging_array, discharging_array, already_normalized=False)
        except ValueError as exc:
            raise InvalidCycleDataError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - tensorflow/keras's own exception types vary
            raise InferenceError(f"SOH inference failed: {exc}") from exc
