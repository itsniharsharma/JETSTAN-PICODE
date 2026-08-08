"""``jetstan-cli deployment`` - Phase 1 placeholder.

Will eventually trigger or inspect a deployment to a device or
deployment group through ``cloud_logics``, once that package owns this
workflow. Today, triggering an update is only ever ``jetstan_deploy.py``
(a sibling module in this same package)'s one-shot MQTT publish,
fleet-wide, with no per-group targeting - see that file for the
current, working mechanism this will eventually extend.
"""

from __future__ import annotations


def run() -> None:
    raise NotImplementedError("deployment: not implemented yet")
