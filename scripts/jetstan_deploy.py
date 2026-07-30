#!/usr/bin/env python3
"""jetstan-deploy: build, publish to PyPI, and trigger every Pi's OTA pull.

Dev-machine-only tool. Deliberately lives outside ``jetstan_agent/`` and
``software/`` (the only two packages ``pyproject.toml``'s
``[tool.setuptools.packages.find]`` includes), so it is never bundled
into the wheel that ships to a Pi.

Usage::

    python scripts/jetstan_deploy.py
    python scripts/jetstan_deploy.py --wait-seconds 60 --yes
    python scripts/jetstan_deploy.py --dry-run   # build + test only

What it does, in order, and why:

1. Reads the version from ``pyproject.toml``.
2. Refuses to proceed if that exact version is already on PyPI - the
   single most common mistake made running these steps by hand this
   project's history: re-uploading a stale ``dist/`` or forgetting to
   bump the version first.
3. Runs the test suite. A red suite blocks the release.
4. Rebuilds ``dist/`` from a clean slate (a stale wheel from a previous
   version sitting in ``dist/`` has caused an accidental re-upload
   attempt before).
5. Runs ``twine upload``. Credentials are entirely twine's own
   responsibility (``TWINE_USERNAME``/``TWINE_PASSWORD`` env vars,
   ``~/.pypirc``, or its normal interactive prompt) - this script never
   reads, stores, or touches them.
6. Waits (default 45s) before telling any Pi to look for the new
   version - PyPI's index takes a short while to propagate after a
   fresh upload, and every "pip says it doesn't exist yet" failure this
   project has hit by hand was exactly this race.
7. Publishes ``{"type": "ota.available", "version": "<version>"}`` to
   the configured MQTT topic, reusing the exact same
   ``jetstan_agent.config.MQTTConfig.from_env()`` the agent itself uses
   (reads credentials from the local, git-ignored ``.env`` file).

This script performs real, hard-to-reverse actions (a public PyPI
upload; an update pushed to every Pi listening on the topic) - it is
meant to be run directly by a person in their own terminal, not
automated into something that runs unattended without review.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
DIST_DIR = REPO_ROOT / "dist"
BUILD_DIR = REPO_ROOT / "build"
EGG_INFO_DIR = REPO_ROOT / "jetstan_agent.egg-info"
PACKAGE_NAME = "jetstan-agent"
DEFAULT_WAIT_SECONDS = 45
_PYPI_VERSION_URL = "https://pypi.org/pypi/{package}/{version}/json"


class DeployError(RuntimeError):
    """Raised when a deploy step fails; aborts every step after it."""


def read_version() -> str:
    """Read ``[project].version`` from ``pyproject.toml``."""
    with PYPROJECT_PATH.open("rb") as handle:
        data = tomllib.load(handle)
    return data["project"]["version"]


def version_already_published(version: str) -> bool:
    """True if this exact version is already live on PyPI.

    A network hiccup here is treated as "can't confirm, don't block" -
    this check is a fast, friendly early warning, not the last line of
    defense. PyPI itself will still hard-reject a genuine duplicate
    upload at the ``twine upload`` step either way.
    """
    url = _PYPI_VERSION_URL.format(package=PACKAGE_NAME, version=version)
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        print(f"Warning: could not verify against PyPI ({exc}); proceeding.")
        return False
    except urllib.error.URLError as exc:
        print(f"Warning: could not verify against PyPI ({exc}); proceeding.")
        return False


def run_tests() -> None:
    print("Running test suite...")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=REPO_ROOT)
    if result.returncode != 0:
        raise DeployError("Test suite failed; aborting deploy.")


def clean_and_build() -> None:
    for path in (DIST_DIR, BUILD_DIR, EGG_INFO_DIR):
        if path.exists():
            shutil.rmtree(path)

    print("Building wheel...")
    result = subprocess.run(
        [sys.executable, "-m", "build", "--wheel"], cwd=REPO_ROOT
    )
    if result.returncode != 0:
        raise DeployError("Build failed; aborting deploy.")


def verify_dist_matches_version(version: str) -> Path:
    """Confirm exactly one wheel was built and it's the expected version.

    Guards against the exact failure hit by hand earlier in this
    project: a leftover wheel from a previous version sitting in
    ``dist/`` getting uploaded alongside (or instead of) the new one.
    """
    wheels = sorted(DIST_DIR.glob("*.whl"))
    if len(wheels) != 1:
        raise DeployError(
            f"Expected exactly one wheel in {DIST_DIR}, found {len(wheels)}: "
            f"{[w.name for w in wheels]}"
        )
    if version not in wheels[0].name:
        raise DeployError(
            f"Built wheel {wheels[0].name} does not match expected version {version}."
        )
    return wheels[0]


def twine_upload(wheel_path: Path) -> None:
    print(f"Uploading {wheel_path.name} to PyPI...")
    result = subprocess.run(
        [sys.executable, "-m", "twine", "upload", str(wheel_path)], cwd=REPO_ROOT
    )
    if result.returncode != 0:
        raise DeployError("twine upload failed; aborting before triggering any Pi.")


def wait_for_propagation(seconds: int) -> None:
    print(f"Waiting {seconds}s for PyPI's index to propagate...")
    time.sleep(seconds)


def publish_ota_message(version: str) -> None:
    """Publish the OTA trigger message every subscribed Pi is listening for."""
    import paho.mqtt.publish as mqtt_publish

    from jetstan_agent.config import ConfigError, MQTTConfig

    try:
        config = MQTTConfig.from_env()
    except ConfigError as exc:
        raise DeployError(
            f"Cannot publish OTA trigger: {exc} (check your local .env file)"
        ) from exc

    payload = json.dumps({"type": "ota.available", "version": version})
    print(f"Publishing OTA trigger to '{config.topic_update}' on {config.host}...")
    mqtt_publish.single(
        config.topic_update,
        payload=payload,
        hostname=config.host,
        port=config.port,
        auth={"username": config.username, "password": config.password},
        tls={},  # default cert verification - matches jetstan_agent/mqtt.py's tls_set()
        # client_id intentionally left unset: paho auto-generates a unique
        # one-shot ID here. Reusing the agent's own client_id ("jetstan-agent")
        # would make the broker disconnect the *running* agent the moment
        # this one-shot publish connects - MQTT brokers drop the older
        # connection when a new one claims the same client_id.
    )
    print(f"OTA trigger published for version {version}.")


def _confirm(version: str, wait_seconds: int) -> bool:
    reply = input(
        f"About to publish jetstan-agent {version} to PyPI and trigger every "
        f"connected Pi to upgrade (after a {wait_seconds}s wait). Continue? [y/N] "
    )
    return reply.strip().lower() in {"y", "yes"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jetstan-deploy", description=__doc__)
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=DEFAULT_WAIT_SECONDS,
        help=f"Seconds to wait after upload before triggering the OTA pull "
        f"(default: {DEFAULT_WAIT_SECONDS}).",
    )
    parser.add_argument(
        "--skip-tests", action="store_true", help="Skip the test suite before building."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build (and test) only - do not upload to PyPI or publish the OTA trigger.",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true", help="Skip the confirmation prompt."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        version = read_version()
        print(f"jetstan-deploy: version {version}")

        if version_already_published(version):
            raise DeployError(
                f"{version} is already on PyPI - bump the version in "
                f"{PYPROJECT_PATH.name} first."
            )

        if not args.skip_tests:
            run_tests()

        clean_and_build()
        wheel_path = verify_dist_matches_version(version)
        print(f"Built {wheel_path.name}")

        if args.dry_run:
            print("--dry-run: stopping before upload/publish.")
            return 0

        if not args.yes and not _confirm(version, args.wait_seconds):
            print("Aborted.")
            return 1

        twine_upload(wheel_path)
        wait_for_propagation(args.wait_seconds)
        publish_ota_message(version)
    except DeployError as exc:
        print(f"Deploy failed: {exc}", file=sys.stderr)
        return 1

    print(f"Deploy of {version} complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
