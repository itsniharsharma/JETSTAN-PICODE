"""One-off pipeline test: command the motor to 95% duty cycle.

Writes the same motor_command.json that POST /motor/speed writes (see
software/sensors/motor_control.py) - jetstan-agent's serial telemetry
thread picks it up and forwards it to the Arduino on its next poll.
Run this on the Pi, with the same environment (ARDUINO_STATE_DIR, etc.)
jetstan-agent.service uses, so it resolves to the same state_dir.
"""

from __future__ import annotations

from software.arduino_updates.config import ArduinoConfig
from software.sensors.motor_control import write_speed_command

TEST_SPEED_PERCENT = 95

if __name__ == "__main__":
    command = write_speed_command(ArduinoConfig.from_env().state_dir, TEST_SPEED_PERCENT)
    print(f"Wrote speed_percent={command.speed_percent} at {command.timestamp}")
