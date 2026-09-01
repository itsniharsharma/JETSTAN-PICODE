# Jetstan EV Software — Architecture

This directory documents the actual, current architecture of `software/`
after the 2026-08-27 restructuring. Every claim here was verified against
running code during that migration, not written speculatively — where
something is aspirational/deferred, it's labeled as such explicitly.

## Contents

- [system-architecture.md](system-architecture.md) — the three-process
  runtime, package layout, and why it's shaped the way it is.
- [hardware-abstraction.md](hardware-abstraction.md) — the `SerialPort`
  Protocol boundary and its two implementations.
- [testbench.md](testbench.md) — the laptop hardware simulator, scenario
  library, and fault injection.
- [virtual-vehicle.md](virtual-vehicle.md) — the deterministic
  battery/vehicle physics model and the Software-in-the-Loop tests it
  drives against the real SOC pipeline.
- [soh-architecture.md](soh-architecture.md) — the SOH inference
  boundary (model/scaler/service/api layering).
- [soc-architecture.md](soc-architecture.md) — the same pattern applied
  to SOC.
- [deployment-architecture.md](deployment-architecture.md) — the Docker
  build, the DAG-based provisioning pipeline, and the OTA/update split.
- [testing-strategy.md](testing-strategy.md) — the test tiers and what
  each one actually covers.
- [adr/](adr/) — the specific decisions made during this migration and
  the second hardening pass, including the ones where we deliberately
  deviated from a more "textbook" approach (no rename, no global clock
  abstraction, no invented buffering system).

## Scope note

This restructuring did **not** move `soc/`, `soh/`, `arduino_updates/`,
`deployment/`, `sensors/`, `test/`, `cli.py`, `handlers.py`, or
`updater.py` into a deeper `domain/`/`application/`/`interfaces/` tree.
See [ADR-001](adr/001-modular-monolith-not-layered-rewrite.md) for why —
in short, `software.deployment` is a real, proven cross-repo import
(`jetstan-agent` calls `from software.deployment import
run_deployment_dag` directly), and several of these packages already
have adequate internal layering. What *did* change: the
`software/software/` double-nesting is gone (moved to a standard `src/`
layout), and a genuine hardware abstraction + scenario-based testbench
now exist where none did before.
