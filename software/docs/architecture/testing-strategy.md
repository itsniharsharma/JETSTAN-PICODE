# Testing Strategy

## Current tiers (94 tests total, all passing as of 2026-08-27)

| Tier | Location | What it covers | Hardware/network needed |
|---|---|---|---|
| Unit | `tests/unit/`, `tests/test_soh_*.py` | `logic/calculations.py`, `sensors/motor_control.py`, `sensors/telemetry_store.py`, `GET /health`, SOH config/cycle-tensor/scaler/service math (fake model injected) | None |
| Contract | `tests/contract/` | The `SerialPort` behavioral contract, run against `SimulatedSerialPort` | None — `RealSerialPort` is **NOT VALIDATED** by this suite (needs real hardware; stated explicitly, not silently skipped) |
| Hardware simulation | `tests/hardware_sim/` | The real `serial_telemetry.py` machinery against 14 scripted/vehicle-driven scenarios, including 3 fault-injection cases | None — `ReactiveSimulatedSerialPort` stands in |
| System (SIL) | `tests/system/` | `VirtualVehicle` driving the REAL `logic.calculations`/`soc.service` pipeline end-to-end | None |
| Deployment | `Dockerfile`'s own `test` stage | Full wheel build + install + pytest run inside the actual container image | Docker — **NOT VALIDATED this session** (Docker Desktop engine unreachable) |

## Filled this session

`logic/calculations.py`, `sensors/motor_control.py`,
`sensors/telemetry_store.py` — previously zero coverage, now real unit
tests (18 tests). `test/server.py`'s new `/health` endpoint — new, tested.
`SerialPort` contract — new tier.

## Honest remaining gap

**`arduino_updates/` (compiler, flasher, provisioner, discovery,
verifier, state_store), `deployment/` (dag, bootstrap, pipeline),
`cli.py`, `handlers.py`, `updater.py`, `gen_sample/simulator.py` still
have no dedicated tests.** These involve real subprocess calls
(`arduino-cli`, `avrdude`) that need more careful mocking than the
file-I/O-only modules filled this session — a reasonable next increment,
not attempted here given the scope already covered. `dag.py` in
particular is a good candidate (pure, no I/O, easy to test in isolation)
and should be the next one picked up.

## Why no `security/`/`e2e/` subdirectories

Unchanged from the previous migration's reasoning: `software/` has no
auth/tenant logic to test (that lives in `cloud-logics`/`jetstan-cli`),
and `system/` already covers the "full stack, real assertions" role
`e2e/` would otherwise duplicate at this project's current scale.
