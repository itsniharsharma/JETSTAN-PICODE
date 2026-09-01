"""Laptop hardware simulation for the Jetstan Arduino serial link.

Feeds the real application code (``software.sensors.serial_telemetry``'s
``_read_and_publish_forever``, unmodified) through
``software.infrastructure.hardware.serial_port.SimulatedSerialPort``
instead of a real USB connection - see ``scenarios.py`` for what's
actually simulated, and ``run.py`` for the ``python -m testbench`` entry
point.

Scoped to the Arduino serial protocol specifically (telemetry + the
ARM/TEST/SAFE motor sequence) - the only real hardware boundary this
project has (see the architecture audit: there is no CAN bus, no GPIO,
no MCU flashing beyond avrdude/arduino-cli, which already have their own
ABC-based adapters in ``arduino_updates/flasher.py`` and
``provisioner.py``). Vehicle-level telemetry (speed/SOC/battery) is a
separate, already-simulated concern (``software.gen_sample.simulator``),
not duplicated here.

Packaging: this is its own small, separately-installable distribution
(``testbench/pyproject.toml``, distribution name ``jetstan-testbench``) -
not a subpackage of ``software``. It depends on ``jetstan_ev_software``
(to drive its real code paths) but is never a dependency of it, and is
never built into the production wheel or the runtime Docker image - see
that pyproject.toml's own description.
"""
