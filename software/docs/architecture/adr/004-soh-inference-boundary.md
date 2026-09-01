# ADR-004: SOH inference boundary wraps a verified deployment package, doesn't reimplement it

## Status
Accepted, 2026-08-27 (supersedes an earlier same-day decision to load a
TensorFlow SavedModel directly).

## Context
See [soh-architecture.md](../soh-architecture.md) for the full trace.
Summary: a frozen SavedModel export failed on every CPU-only machine
(`CudnnRNNV3`, no fallback kernel, confirmed via GraphDef inspection and
independently corroborated by a `tf2onnx` conversion attempt). The
project owner then supplied a verified replacement deployment package:
`inference.py` (rebuilds the Keras architecture live, loads
`.weights.h5`), `feature_scaler.pkl`, `model_config.json`,
`deployment_manifest.json` (SHA256-hashed, with a recorded CPU-inference
verification run).

## Decision
`software.soh.model.SOHModel` is a thin wrapper delegating to
`software.soh.inference.SoHModel` (shipped as-is, unmodified,
integrity-verified against the manifest's hashes). It is **not**
reimplemented — the verified package is the authoritative source for
model architecture, weight loading, and feature scaling.
`cycle_builder.py`, `scaler.py` (status-only now), `service.py`,
`api.py`, `schemas.py` all keep their pre-existing shape from before this
package swap; only `model.py`'s internals and `service.py`'s removal of
a now-redundant manual pre-scaling step changed.

## Consequences
- `software.soh.model.run()`'s public contract is unchanged
  (`run(charging_raw, discharging_raw) -> float`), so `service.py`,
  `api.py`, and every test that doesn't touch model internals were
  unaffected by the swap.
- Verified end-to-end on CPU, not assumed: 319,997 params (matches the
  manifest), three repeated inference calls with identical output, full
  chain (simulator → service → model → inference.py) proven live through
  the actual dashboard.
- The disclosed feature-construction gap (`cycle_builder.py`'s broadcast
  assumption for 8 of 9 features) is unchanged by this ADR — it concerns
  what feeds the model, not how the model itself is loaded.
