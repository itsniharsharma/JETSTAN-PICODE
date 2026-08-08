"""Pure domain types for the deployment engine.

Deliberately minimal for v1: the engine has exactly four
responsibilities (validate release, resolve devices, publish MQTT,
report success/failure - see ``service.py``) and persists nothing.
There is no deployment log, no deployment id, no history - a
deployment's entire lifetime is one function call, and
``DeploymentResult`` is its entire output, never written anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DeploymentFilters:
    """Composable, AND-only metadata filters. AND-only is sufficient for
    every example in this module's spec (Batch=QA AND Division=PB AND
    Model=Activa-E) - OR/NOT composition was never asked for and isn't
    built speculatively."""

    batch: str | None = None
    division: str | None = None
    subdivision: str | None = None
    model: str | None = None
    manufactured_after: datetime | None = None

    def is_empty(self) -> bool:
        return not any(
            (self.batch, self.division, self.subdivision, self.model, self.manufactured_after)
        )


@dataclass(frozen=True)
class MatchedDevice:
    """The minimum a deployment needs to know about a device it matched."""

    device_uuid: str
    serial_number: str


@dataclass(frozen=True)
class DeploymentResult:
    """The engine's entire output - success or failure, per its own
    fourth and final responsibility. Not persisted anywhere."""

    release_version: str
    matched_device_count: int
    published: bool
