# Virtual Vehicle / Software-in-the-Loop

## What it is

`testbench/virtual_vehicle.py` — a deterministic, stateful, seeded
physics model (`VirtualVehicle` + `BatteryPack`). It simulates the
**physical world only**: pack voltage/current/temperature evolving under
load or charge, and capacity fade/internal-resistance growth over
cycles. **It does not compute SOC, SOH, or any Jetstan business logic** —
those numbers only ever come from the real runtime consuming this
module's output, the same way real hardware would feed it.

```
VirtualVehicle.tick(mode, dt) -> SensorReading (voltage, current, temp, speed)
        │
        ├─► testbench/scenarios.py's _tlm_line() → ReactiveSimulatedSerialPort
        │        → REAL start_serial_telemetry() → REAL telemetry_store
        │
        └─► tests/system/test_sil_soc.py: fed DIRECTLY into
                 REAL software.logic.calculations.calculate_soc()
                 REAL software.soc.service.SOCService (onnxruntime inference)
```

One virtual vehicle, two real consumption paths — proving both the
hardware boundary (serial) and the direct-call boundary (SOC service)
respond correctly to the same simulated physics.

## Verified claims (from `tests/system/test_sil_soc.py`, run this session)

- Sustained discharge (`DriveMode.NORMAL_DRIVE`) → real `calculate_soc()`
  reduces SOC. **VERIFIED.**
- Sustained charge (`DriveMode.CHARGING`) → real `calculate_soc()`
  increases SOC. **VERIFIED.**
- `process_sample()` (the exact function the real dashboard calls every
  tick) accepts a `VirtualVehicle` reading with zero adaptation.
  **VERIFIED.**
- The real, onnxruntime-backed `SOCService` runs inference against
  virtual telemetry without error across 5 consecutive ticks.
  **VERIFIED** (wiring only — the model's own calibration is a
  pre-existing, disclosed gap; see `soc/config.py`).
- 20 simulated drive+charge cycles measurably fade
  `pack.true_soh_fraction`. **VERIFIED** (of the simulator's own
  physics — this is a sanity check on `VirtualVehicle`, not a claim
  about the real SOH model).

## What is NOT built

- SOH's `CycleRecord` inputs (QC/QD/IR/Tmax/Tmin/Tavg/chargetime) are
  **not yet derived from `VirtualVehicle`** — `software/tests/soh_cycle_simulator.py`
  remains a separate, independent generator. Unifying them (deriving
  per-cycle SOH summary stats from the same `BatteryPack` that drives
  SOC) is a reasonable next increment, not done this session.
- No CAN/GPIO/generic-MCU simulation — none of that hardware exists in
  this project (see `docs/architecture/hardware-abstraction.md`).
- Per-cell electrochemistry — `BatteryPack.cells` exists (structurally)
  but every cell just mirrors `pack_voltage_v / cell_count`; there's no
  real per-cell imbalance model. Deliberately out of scope — the brief
  itself says "does NOT need automotive-grade physical accuracy yet."

## Determinism

`VirtualVehicle(seed=N)` uses its own `random.Random(seed)` instance
(never the global `random` module) — the same seed and the same
sequence of `tick()`/`run()` calls reproduce byte-identical output every
run. Every scenario in `testbench/scenarios.py` derived from a vehicle
uses a fixed seed (`hash(name) % 2**31`), so `python -m testbench` is
fully repeatable.
