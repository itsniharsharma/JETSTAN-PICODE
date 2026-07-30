"""Loads ``xgboost_soc.onnx`` exactly once and keeps it warm in memory.

``ONNXModel`` is a thread-safe singleton (double-checked locking, same
shape as the singleton pattern ``software/sensors/serial_telemetry.py``
uses for its process-wide reader): the first caller pays the load cost,
every caller after that reuses the same in-memory
``onnxruntime.InferenceSession`` - reloading an ONNX file per prediction
would be both slow (real disk + graph-parsing cost) and pointless, since
the model itself never changes between requests.
"""

from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
import threading

from software.soc.config import MODEL_INPUT_NAME, ONNX_PROVIDERS, SOCConfig
from software.soc.exceptions import InferenceError, ModelLoadError

logger = logging.getLogger(__name__)

# Exact pins, matching pyproject.toml's own copies - kept here too
# because of the exact problem this bootstrap exists to fix (see below):
# an already-deployed device's pip install --no-deps OTA update never
# re-reads pyproject.toml, so this is the only place that actually
# matters for an existing fleet device.
_NUMPY_REQUIREMENT = "numpy==2.5.1"
_ONNXRUNTIME_REQUIREMENT = "onnxruntime==1.28.0"
_INSTALL_TIMEOUT_SECONDS = 180


def _ensure_soc_dependencies_installed() -> None:
    """Install numpy/onnxruntime into this interpreter, if either is missing.

    Necessary because of how ``jetstan_agent`` self-updates: every OTA
    push runs ``pip install --no-deps --upgrade jetstan-agent==<version>``
    deliberately (see ``updater.py``'s docstring / ``TECHNICAL.md`` Sec
    6.3), so a dependency can never silently change under a live fleet
    outside a real, tested release. The flip side: a device that was
    already provisioned *before* these two were added to
    ``pyproject.toml`` will never pick them up through a normal OTA push,
    no matter how many future versions ship - only a fresh
    ``jetstan-agent-install`` re-reads dependencies from scratch. This
    self-heals on first import instead, the same pattern
    ``software/deployment/dependencies.py`` already established for
    ``pyserial`` - just duplicated rather than imported from there,
    since ``software/soc/`` is meant to stay fully self-contained (see
    README.md).
    """
    missing = [
        requirement
        for module_name, requirement in (
            ("numpy", _NUMPY_REQUIREMENT),
            ("onnxruntime", _ONNXRUNTIME_REQUIREMENT),
        )
        if importlib.util.find_spec(module_name) is None
    ]
    if not missing:
        return

    logger.info("Installing missing SOC dependencies: %s", missing)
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
    logger.info("SOC dependencies installed successfully.")


try:
    import numpy as np
    import onnxruntime as ort
except ImportError:
    _ensure_soc_dependencies_installed()
    import numpy as np
    import onnxruntime as ort


class ONNXModel:
    """A loaded ONNX model, ready to run inference.

    Construct via :meth:`instance`, not directly - that's what enforces
    the singleton contract. Direct construction (``ONNXModel(config)``)
    is still available for tests that want an isolated instance.
    """

    _instance: "ONNXModel | None" = None
    _instance_lock = threading.Lock()

    def __init__(self, config: SOCConfig) -> None:
        if not config.model_path.is_file():
            raise ModelLoadError(f"ONNX model not found at {config.model_path}.")

        try:
            self._session = ort.InferenceSession(
                str(config.model_path), providers=list(ONNX_PROVIDERS)
            )
        except Exception as exc:  # noqa: BLE001 - wrap whatever onnxruntime raises
            raise ModelLoadError(f"Failed to load ONNX model: {exc}") from exc

        input_names = [i.name for i in self._session.get_inputs()]
        if MODEL_INPUT_NAME not in input_names:
            raise ModelLoadError(
                f"Expected input '{MODEL_INPUT_NAME}' not found in model "
                f"(model declares: {input_names})."
            )

        self.model_path = config.model_path
        self.input_name = MODEL_INPUT_NAME
        self.output_names = [o.name for o in self._session.get_outputs()]
        logger.info(
            "SOC model loaded: %s (input=%s, outputs=%s, providers=%s)",
            config.model_path.name,
            self.input_name,
            self.output_names,
            self._session.get_providers(),
        )

    @classmethod
    def instance(cls, config: SOCConfig | None = None) -> "ONNXModel":
        """Return the process-wide singleton, loading it on first call."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls(config or SOCConfig.from_env())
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

    def run(self, feature_vector: list[float]) -> float:
        """Run inference on one feature vector and return the raw SOC value.

        Raises :class:`InferenceError` if onnxruntime itself fails, or
        if the output isn't the single scalar this module expects -
        never lets a malformed/unexpected model output propagate as a
        silently-wrong number.
        """
        input_array = np.asarray([feature_vector], dtype=np.float32)
        try:
            outputs = self._session.run(None, {self.input_name: input_array})
        except Exception as exc:  # noqa: BLE001 - onnxruntime's own exception types vary
            raise InferenceError(f"ONNX Runtime inference failed: {exc}") from exc

        if not outputs:
            raise InferenceError("ONNX Runtime returned no outputs.")

        raw_output = np.asarray(outputs[0]).reshape(-1)
        if raw_output.size != 1:
            raise InferenceError(
                f"Expected a single scalar output, got shape {outputs[0].shape}."
            )
        return float(raw_output[0])
