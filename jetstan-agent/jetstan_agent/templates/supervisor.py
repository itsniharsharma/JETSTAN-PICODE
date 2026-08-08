"""Never-upgraded supervisor: launches the agent, rolls back a bad release.

Deliberately standalone: this file is copied verbatim by ``installer.py``
to ``/opt/jetstan/supervisor.py`` - a location ``pip install --upgrade
jetstan-agent`` never touches, because that command only rewrites files
under ``venv/lib/.../site-packages/jetstan_agent/``. systemd's
``ExecStart=`` invokes *this* file, not ``jetstan_agent`` directly.

Why this has to exist as a separate file at all: if a bad release fails
at import time (not just at runtime), any recovery logic written as a
normal ``jetstan_agent`` submodule would die with it before ever running
- the exact thing meant to save the fleet would be destroyed by the same
release that broke it. Keeping this file outside the upgraded package,
stdlib-only, with no ``jetstan_agent`` import at all, is what makes it
survive a release that breaks everything else.

Also importable as ``jetstan_agent.templates.supervisor`` for unit
testing (``jetstan_agent/templates/`` is a real package for
``importlib.resources`` purposes) - but that import path is never used in
production. On the Pi, only the standalone copy at
``/opt/jetstan/supervisor.py``, run as ``python3 /opt/jetstan/supervisor.py``,
ever actually executes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PACKAGE_NAME = "jetstan-agent"
ATTEMPT_THRESHOLD = 3
_PIP_TIMEOUT_SECONDS = 300
_VERSION_CHECK_TIMEOUT_SECONDS = 15

# Fixed, not configurable - same project-wide convention as installer.py's
# own hardcoded OPT_DIR/ETC_DIR (these paths are this project's contract
# with itself, not a per-install setting).
STATE_DIR = Path("/var/lib/jetstan")
MARKER_PATH = STATE_DIR / "update_state.json"
# Computed relative to this file's own location (a sibling of venv/),
# rather than hardcoding /opt/jetstan a second time in a second file.
VENV_PYTHON = Path(__file__).resolve().parent / "venv" / "bin" / "python"


def _log(message: str) -> None:
    # No jetstan_agent.logger - this must work even if the installed
    # package is completely broken. StandardError=journal (already set in
    # the systemd unit) captures this the same as everything else.
    print(f"[supervisor] {message}", file=sys.stderr, flush=True)


def read_marker() -> dict | None:
    """Read the update marker. Any failure (missing, corrupt, partial
    write) is treated as "nothing pending" - fails open, never a crash
    source."""
    try:
        return json.loads(MARKER_PATH.read_text())
    except Exception:  # noqa: BLE001 - deliberately catches everything, see docstring
        return None


def write_marker(data: dict) -> None:
    """Best-effort write - a failure here must not stop the supervisor
    from doing its job, just means the next boot won't see this update."""
    try:
        MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = MARKER_PATH.with_name(MARKER_PATH.name + ".tmp")
        tmp_path.write_text(json.dumps(data))
        os.replace(tmp_path, MARKER_PATH)
    except Exception as exc:  # noqa: BLE001 - see docstring
        _log(f"failed to write update marker: {exc}")


def get_installed_version() -> str | None:
    """Currently-installed jetstan-agent version, via package metadata -
    not by importing jetstan_agent, which may be exactly what's broken."""
    try:
        result = subprocess.run(
            [
                str(VENV_PYTHON),
                "-c",
                "import importlib.metadata as m; print(m.version('jetstan-agent'))",
            ],
            capture_output=True,
            text=True,
            timeout=_VERSION_CHECK_TIMEOUT_SECONDS,
            check=False,
        )
    except Exception:  # noqa: BLE001 - see module docstring
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def attempt_downgrade(previous_version: str) -> bool:
    """Try to pip-install back to ``previous_version``. Returns success."""
    _log(f"attempting rollback to {PACKAGE_NAME}=={previous_version}...")
    try:
        result = subprocess.run(
            [
                str(VENV_PYTHON),
                "-m",
                "pip",
                "install",
                "--no-input",
                "--no-deps",
                f"{PACKAGE_NAME}=={previous_version}",
            ],
            capture_output=True,
            text=True,
            timeout=_PIP_TIMEOUT_SECONDS,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 - see module docstring
        _log(f"rollback pip install raised: {exc}")
        return False
    if result.returncode != 0:
        _log(f"rollback pip install failed: {result.stderr.strip()}")
        return False
    _log(f"rollback to {previous_version} succeeded")
    return True


def launch_agent() -> int:
    """Run the real agent as a child process; return its exit code.

    A subprocess, not an in-process import: an import-time crash in
    jetstan_agent then only ever kills the child, never this process, so
    this function always returns cleanly with a code to report.
    Environment is inherited unmodified, so NOTIFY_SOCKET (systemd's
    watchdog/readiness channel) still reaches the child correctly even
    though it's not the process systemd directly spawned - which is also
    why the unit sets NotifyAccess=all, not the default "main".
    """
    try:
        result = subprocess.run([str(VENV_PYTHON), "-m", "jetstan_agent", "run"])
    except Exception as exc:  # noqa: BLE001 - see module docstring
        _log(f"failed to launch jetstan_agent: {exc}")
        return 1
    return result.returncode


def decide_and_run() -> int:
    """The actual rollback decision, isolated from ``main()``'s safety net
    so it's directly unit-testable without touching process exit codes."""
    marker = read_marker()
    if marker is None:
        return launch_agent()

    installed = get_installed_version()
    if installed is None or marker.get("target_version") != installed:
        # Stale or irrelevant marker (or version lookup itself failed) -
        # nothing actionable, don't block a normal launch over it.
        return launch_agent()

    attempts = int(marker.get("attempts", 0)) + 1
    marker["attempts"] = attempts
    write_marker(marker)  # persisted before deciding - a crash right here
    # still leaves the next boot with the correct attempt count.

    if attempts <= ATTEMPT_THRESHOLD:
        return launch_agent()

    # Threshold exceeded: this version has failed repeatedly. Don't run
    # the same broken code again this boot - go straight to recovery.
    if marker.get("rollback_attempted"):
        _log(
            "rollback already attempted and this version is still failing; "
            "giving up on automatic recovery, manual intervention needed"
        )
        return launch_agent()  # best effort; systemd's own limits take over from here

    previous_version = marker.get("previous_version")
    if not previous_version:
        _log("no previous version recorded; cannot roll back")
        return launch_agent()

    if attempt_downgrade(previous_version):
        write_marker(
            {
                "target_version": previous_version,
                "previous_version": previous_version,
                "attempts": 0,
                "rollback_attempted": True,
            }
        )
        _log(f"restarting into {previous_version}")
        return 1  # exit non-zero so systemd's Restart=always relaunches into it

    _log("downgrade attempt failed; will retry on next restart")
    return launch_agent()  # best effort this round


def main() -> int:
    """Top-level entrypoint. Never lets its own logic prevent the agent
    from launching - any unexpected error here falls back to a plain
    launch, the same as if no update were pending at all."""
    try:
        return decide_and_run()
    except Exception as exc:  # noqa: BLE001 - see module docstring
        _log(f"supervisor logic failed unexpectedly ({exc}); launching normally")
        return launch_agent()


if __name__ == "__main__":
    sys.exit(main())
