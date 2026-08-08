"""Future home of device/fleet identity processing (auth,
registration) - distinct from ``JETSTAN_MQTT_CLIENT_ID``, the per-device
MQTT identity ``jetstan_agent/config.py`` already derives from
``/etc/machine-id`` today, which is a separate, already-working
mechanism this will never replace.

Empty in this phase.
"""

from __future__ import annotations
