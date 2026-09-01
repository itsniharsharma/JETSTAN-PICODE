"""Maintains the rolling 64-sample x 5-feature window
``jetstan_soc_production.onnx`` requires.

This is genuinely new: the previous SOC implementation was single-shot
(one reading in, one prediction out - see ``FeatureEngineer`` in the
project's git history, which computed dv/di + rolling *means* for an
8-feature XGBoost vector, never a raw temporal sequence). No existing
history/replay buffer in this codebase does what this model needs -
confirmed by inspecting ``sensors/telemetry_store.py`` (holds only the
single *latest* reading, not a window) and the old ``features.py``
(engineered scalars, not a raw sequence) before writing this file, per
the integration brief's own "reuse it rather than duplicating"
instruction. There was nothing to reuse.

Each row is ``[voltage_v, current_a, temperature_c, abs(current_a),
time_delta_s]`` - the model's own 5 features, in its own order (see
``config.FEATURE_NAMES``). ``time_delta_s`` is computed from the
timestamp of the *previous* push, not read from the caller - the
existing ``estimate_soc(voltage_v, current_a, temperature_c)`` call site
in ``test/server.py`` has no timestamp parameter and this integration
does not add one (preserving that external contract), so wall-clock time
at push-time is what stands in for it.
"""

from __future__ import annotations

import threading
from collections import deque

from software.soc.exceptions import InsufficientHistoryError
from software.soc.telemetry import TelemetrySample


class SequenceBuffer:
    """A thread-safe rolling window of the last ``sequence_length`` valid samples.

    Only ever receives samples that already passed
    ``telemetry.validate_telemetry`` - "no malformed samples enter
    inference" is satisfied by construction (an invalid reading is never
    pushed at all, not pushed-then-filtered), not by extra checking here.
    """

    def __init__(self, sequence_length: int) -> None:
        if sequence_length < 1:
            raise ValueError(f"sequence_length must be >= 1, got {sequence_length}.")
        self._sequence_length = sequence_length
        self._lock = threading.Lock()
        self._rows: deque[list[float]] = deque(maxlen=sequence_length)
        self._last_timestamp: float | None = None

    def push(self, sample: TelemetrySample, timestamp: float) -> None:
        """Append one validated sample, oldest-evicted-first once full.

        ``timestamp`` must be monotonically non-decreasing across calls
        for ``time_delta_s`` to mean anything - callers pass
        ``time.time()`` in production; tests pass whatever fixed/synthetic
        clock they want, exactly why this isn't read internally via
        ``time.time()`` here.
        """
        with self._lock:
            time_delta_s = 0.0 if self._last_timestamp is None else max(0.0, timestamp - self._last_timestamp)
            self._last_timestamp = timestamp
            self._rows.append(
                [
                    sample.voltage_v,
                    sample.current_a,
                    sample.temperature_c,
                    abs(sample.current_a),
                    time_delta_s,
                ]
            )

    @property
    def is_ready(self) -> bool:
        with self._lock:
            return len(self._rows) >= self._sequence_length

    @property
    def sample_count(self) -> int:
        with self._lock:
            return len(self._rows)

    def as_sequence(self) -> list[list[float]]:
        """The current window, oldest-first, as a plain nested list ready
        for ``numpy.asarray(...).reshape(1, sequence_length, feature_count)``.

        Raises :class:`InsufficientHistoryError` if fewer than
        ``sequence_length`` samples have been pushed yet - "inference
        does not occur until 64 valid samples are available" is enforced
        here, at the one place a sequence is ever handed out, not
        scattered across callers.
        """
        with self._lock:
            if len(self._rows) < self._sequence_length:
                raise InsufficientHistoryError(
                    f"Only {len(self._rows)}/{self._sequence_length} valid samples "
                    "accumulated so far; inference requires a full window."
                )
            return [list(row) for row in self._rows]

    def reset(self) -> None:
        """Discard the whole window - not currently called automatically
        anywhere (the existing ``estimate_soc`` call site has no
        discontinuity/reset signal to trigger it), but exposed for a
        future caller that detects one (e.g. a serial reconnect) without
        needing a new buffer type."""
        with self._lock:
            self._rows.clear()
            self._last_timestamp = None
