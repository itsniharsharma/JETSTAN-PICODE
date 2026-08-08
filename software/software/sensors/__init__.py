"""Real sensor telemetry (voltage, temperature) read from the vehicle's
Arduino over USB serial.

Split into two modules because two different OS processes are involved:

- ``serial_telemetry`` - the writer. Owns the actual serial connection;
  runs inside ``jetstan_agent``, started once per restart by
  ``software/deployment/pipeline.py``'s ``start_serial_telemetry`` task.
- ``telemetry_store`` - the reader. Used by ``software/test/server.py``
  (the optional dashboard server, started separately from
  ``jetstan-agent.service`` - see TECHNICAL.md Sec 3.4), which has no
  business opening the serial port itself.

They hand off through a small JSON file under the same
``/var/lib/jetstan`` state directory ``arduino_updates`` already uses
for firmware fingerprints - the same pattern, just written continuously
instead of only on change.
"""

from __future__ import annotations
