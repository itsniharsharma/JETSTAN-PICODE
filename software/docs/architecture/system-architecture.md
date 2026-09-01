# System Architecture

## Package layout

```
software/                    <- repo root
├── src/
│   └── software/             <- the ONE importable package (was software/software/, now flat under src/)
│       ├── soc/               feature: SOC inference (ONNX)
│       ├── soh/                feature: SOH inference (Keras, weights-only)
│       ├── arduino_updates/    feature: firmware compile/flash/verify (has its own ABC adapters)
│       ├── deployment/         feature: the provisioning DAG (bootstrap -> validate -> compile -> flash -> telemetry)
│       ├── sensors/            feature: serial telemetry reader, motor command IPC
│       ├── infrastructure/     NEW: hardware.serial_port (Protocol + Real/Simulated adapters)
│       ├── test/                the FastAPI dashboard (name predates this migration; not renamed - see ADR-001)
│       ├── frontend/            dashboard static HTML
│       ├── gen_sample/          vehicle telemetry simulator (SOC-facing, separate from the Arduino serial simulator)
│       ├── logic/               SOC/SOH/RUL calculation formulas
│       ├── cli.py               `jetstan-ev` console script
│       ├── handlers.py          MQTT custom command handlers (software.available)
│       ├── updater.py           pip-based self-update
│       └── _dotenv.py           shared config-loading (env -> /etc/jetstan/agent.env -> local .env)
├── testbench/                 NEW: scenario-based Arduino serial simulator
├── tests/
│   ├── (unit-ish tests, flat - soh_* files)
│   └── hardware_sim/           NEW: scenario tests against the real serial_telemetry code
├── docker/                     smoke_test.py (CI-only, never shipped)
├── Dockerfile
└── pyproject.toml
```

`pyproject.toml`'s distribution name (`jetstan_ev_software`) and import
name (`software`) are both **unchanged** — see ADR-001. Only the
*physical* location changed (`software/software/*` → `software/src/software/*`,
via `[tool.setuptools.packages.find] where = ["src"]`), which is
invisible to every `import software.x` statement anywhere, in this repo
or in `jetstan-agent`.

## Runtime — three cooperating processes

```
jetstan-agent (systemd)                 dashboard (FastAPI)          jetstan-ev CLI
  deployment DAG:                        software.test.server          (ad hoc invocation)
  bootstrap → validate → compile               │                            │
  → verify/flash → start_serial_telemetry      │                            │
         │ (owns the ONE real serial            │                            │
         │  connection - see                    │                            │
         │  hardware-abstraction.md)             │                            │
         ▼                                       ▼                            ▼
              /var/lib/jetstan/*.json  (atomic_write-based shared state)
              telemetry, pending motor commands, test requests/results
```

No direct calls between these three processes — they coordinate purely
through the shared state directory. This is deliberate (see
`sensors/motor_control.py`'s own docstring): exactly one thread ever
owns the real serial port, and every other process/thread only ever
reads or writes small JSON files.

## What's genuinely new after this migration

1. `src/` layout (no more `/software/software`).
2. `software.infrastructure.hardware.serial_port` — a `Protocol` +
   `RealSerialPort` (thin pyserial wrapper) + `SimulatedSerialPort` +
   `testbench.scenarios.ReactiveSimulatedSerialPort`.
3. `testbench/` — 8 deterministic scenarios (4 telemetry, 4 motor-test
   including 3 fault-injection cases), runnable via `python -m testbench`
   or as pytest (`tests/hardware_sim/`).
4. `docs/architecture/` (this directory).

## What deliberately did NOT change

Every feature package's *internal* location and its *external* import
surface (`software.deployment.run_deployment_dag`,
`software.test.server:app`, `software.cli:main`, `software.soc.*`,
`software.soh.*`). See ADR-001.
