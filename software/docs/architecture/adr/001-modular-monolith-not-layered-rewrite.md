# ADR-001: Modular monolith, feature-organized — not a full domain/application/infrastructure rewrite

## Status
Accepted, 2026-08-27.

## Context
The migration brief's target architecture shows every feature package
(`soc/`, `soh/`, `arduino_updates/`, `deployment/`, `sensors/`) moved
into a layered `domain/`/`application/`/`infrastructure/`/`interfaces/`
tree, and the package renamed from `software` to `jetstan`.

During reconnaissance (before any file was moved), a grep across the
whole repo found:

```python
# jetstan-agent/jetstan_agent/cli.py:113
from software.deployment import run_deployment_dag
```

a real, direct, cross-repo Python import — not merely a `pip install`
relationship. `Dockerfile`'s `CMD` also references `software.test.server:app`
directly, and `pyproject.toml`'s console script is `software.cli:main`.

## Decision
1. **Do not rename the top-level package from `software` to `jetstan`.**
   No functional benefit; the blast radius (this repo's own Docker/CI,
   `jetstan-agent`'s direct import, `jetstan-cli`) is large for a purely
   cosmetic change.
2. **Do not move `deployment/`, `arduino_updates/`, `sensors/`, `test/`,
   `cli.py` into a deeper `application/`/`interfaces/` tree.** These are
   the modules with proven external contracts. Moving them would require
   either breaking `jetstan-agent` or adding compatibility re-export
   shims purely for taxonomy — complexity added for the appearance of a
   complete reorg, not for any real benefit.
3. **Do** eliminate the `software/software/` double-nesting via a
   standard `src/` layout (zero import-path changes anywhere, since only
   the physical location changed, not the Python package name).
4. **Do** add genuinely new, load-bearing structure where none existed:
   `software.infrastructure.hardware` (the serial Protocol) and
   `testbench/` (the scenario simulator) — see ADR-002 and ADR-003.

## Consequences
- Lower migration risk: no cross-repo contract broken, verified directly
  (`from software.deployment import run_deployment_dag` still resolves
  after the `src/` move).
- The codebase is not "layered" in the textbook DDD sense — it's
  organized by feature, with each feature already reasonably layered
  internally (config/exceptions/model/service for `soc`/`soh`;
  config/discovery/flasher/verifier for `arduino_updates`). This was
  true before this migration and remains true after it.
- If a future need genuinely requires moving `deployment`/`arduino_updates`
  behind a formal application-layer boundary, `jetstan-agent`'s import
  will need a compatibility shim or a coordinated cross-repo change at
  that time — not attempted preemptively here.
