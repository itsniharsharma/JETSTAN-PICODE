# ADR-006: Offline-first is already true by construction; no buffering system built

## Status
Accepted, 2026-08-27.

## Context
The brief asks to test "network disappears" behavior and, "if the
existing architecture supports this requirement," buffer telemetry and
sync it on reconnect — explicitly cautioning: "Do not invent cloud
infrastructure if it does not exist yet. Instead establish the correct
local abstraction and test boundary."

Grepped `software/src/software` for `buffer|offline|queue|outbox`:
**zero matches.** Tracing the actual data flow: `software/` itself makes
no outbound network calls in its read/serve path at all.
- SOC/SOH/telemetry are served from local state (files, in-memory) —
  `test/server.py`'s `/telemetry`, `/soc`, `/soh`, `/health` endpoints
  never touch the network to answer a request.
- `updater.py` calls PyPI (`pip install`) only when an OTA update is
  actively being applied — a failure there simply fails that one update
  attempt; it doesn't affect telemetry/SOC/SOH availability at all.
- MQTT is entirely `jetstan-agent`'s concern, not `software/`'s — this
  package's own architecture already established that boundary (see
  `_dotenv.py`'s docstring: "software/ never imports jetstan_agent").

## Decision
**No buffering/outbox system was built.** The correct finding is that
`software/`'s own local-serving boundary is already offline-first by
construction: nothing in the request-serving path depends on network
reachability. Building a buffering system now would be inventing
infrastructure for a problem that, at this package's boundary, doesn't
exist.

The one genuine network dependency in this package (`updater.py`'s pip
install) already fails safely and observably: `apply_update()` returns
`False` on any pip failure (timeout or non-zero exit), which
`handlers.py`'s `_install_and_restart` already checks before doing
anything further (no restart, no partial-update state) — confirmed by
reading that code, not assumed.

## Consequences
- `GET /health`'s new `hardware`/`soc_model` fields report on *local*
  state only, by design — there is no `network` health field, because
  this process makes no request-time network calls to report on.
- If MQTT connectivity loss ever needs telemetry buffering (e.g. so a
  vehicle that goes out of range doesn't lose data), that's an
  architectural boundary that belongs to `jetstan-agent` (the MQTT
  owner), not `software/` — worth a future ADR *in that repo*, not
  fabricated here.
