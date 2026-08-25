"""Docker image smoke test for jetstan_ev_software (Phase 1 - artifact only).

Starts the given image as a container, waits for it to become healthy via
the SOC module's own existing ``GET /soc/status`` endpoint (see
``software/soc/api.py`` - "for health checks and the dashboard's Model
status indicator", not invented for this script), confirms the dashboard's
root page responds as expected too, then tears the container down. Exits 0
on success, non-zero otherwise - the same pass/fail contract CI
(``.github/workflows/docker-publish.yml``) gates the GHCR push on.

stdlib only (subprocess + urllib), matching every other external-process/
one-shot-HTTP-call already in this repo (see
``jetstan-cli/jetstan_cli/jetstan_deploy.py``,
``jetstan-agent/jetstan_agent/control_plane_client.py``) - no new
dependency for a build-time script that never itself ships in the image.

Usage:
    python software/docker/smoke_test.py jetstan-edge:0.1.12
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

_CONTAINER_NAME = "jetstan-edge-smoke-test"
_PORT = 8000
_STARTUP_TIMEOUT_SECONDS = 30.0
_POLL_INTERVAL_SECONDS = 1.0


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=check)


def _start_container(image: str) -> None:
    _run("docker", "rm", "-f", _CONTAINER_NAME, check=False)  # clean slate from a prior run
    _run(
        "docker", "run", "-d", "--rm",
        "--name", _CONTAINER_NAME,
        "-p", f"{_PORT}:{_PORT}",
        image,
    )


def _stop_container() -> None:
    _run("docker", "stop", _CONTAINER_NAME, check=False)


def _wait_for_status() -> dict:
    """Poll GET /soc/status until it responds or _STARTUP_TIMEOUT_SECONDS elapses."""
    deadline = time.monotonic() + _STARTUP_TIMEOUT_SECONDS
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{_PORT}/soc/status", timeout=3) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            last_error = exc
            time.sleep(_POLL_INTERVAL_SECONDS)
    raise RuntimeError(f"Container never became ready within {_STARTUP_TIMEOUT_SECONDS}s: {last_error}")


def _check_dashboard_root() -> None:
    with urllib.request.urlopen(f"http://127.0.0.1:{_PORT}/", timeout=5) as resp:
        if resp.status != 200:
            raise RuntimeError(f"GET / returned {resp.status}, expected 200")
        body = resp.read().decode("utf-8", errors="ignore")
        if "JETSTAN" not in body:
            raise RuntimeError("GET / did not return the expected dashboard HTML")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="Image reference to test, e.g. jetstan-edge:0.1.12")
    args = parser.parse_args(argv)

    print(f"Starting container from {args.image} ...")
    try:
        _start_container(args.image)
    except subprocess.CalledProcessError as exc:
        print(f"FAIL: docker run failed: {exc.stderr}", file=sys.stderr)
        return 1

    try:
        print("Waiting for GET /soc/status ...")
        status = _wait_for_status()
        print(f"  -> {status}")
        if "model_loaded" not in status:
            print("FAIL: /soc/status response missing 'model_loaded' field", file=sys.stderr)
            return 1
        if not status["model_loaded"]:
            print("FAIL: SOC model did not load inside the container", file=sys.stderr)
            return 1

        print("Checking dashboard root page (GET /) ...")
        _check_dashboard_root()

        print("PASS: container started, ONNX model loaded, dashboard reachable.")
        return 0
    except RuntimeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    finally:
        print("Stopping container ...")
        _stop_container()


if __name__ == "__main__":
    sys.exit(main())
