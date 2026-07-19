"""Thin wrappers over systemctl/journalctl for the jetstan-agent service.

These are deliberately dumb passthroughs: build the argv, run it, forward
the exit code. All service-lifecycle logic lives in systemd itself.
"""

from __future__ import annotations

import subprocess

SERVICE_NAME = "jetstan-agent"


def status() -> int:
    return subprocess.run(["systemctl", "status", SERVICE_NAME]).returncode


def start() -> int:
    return subprocess.run(["systemctl", "start", SERVICE_NAME]).returncode


def stop() -> int:
    return subprocess.run(["systemctl", "stop", SERVICE_NAME]).returncode


def restart() -> int:
    return subprocess.run(["systemctl", "restart", SERVICE_NAME]).returncode


def logs(lines: int = 100, follow: bool = True) -> int:
    command = ["journalctl", "-u", SERVICE_NAME, "-n", str(lines)]
    if follow:
        command.append("-f")
    return subprocess.run(command).returncode
