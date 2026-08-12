#!/usr/bin/env python3
"""jetstan-deploy: build, publish to PyPI, and trigger every Pi's OTA pull.

Dev-machine-only tool. Never assumes "repository root == the package
being released" - every operation targets one explicitly-named package
(``--package agent`` or ``--package cli``), resolved through
:data:`PACKAGES` below, each entry fully self-contained (its own source
directory, its own ``pyproject.toml``, its own ``dist/``). This is the
direct fix for a real incident: a stale, untracked
``jetstan-agent/pyproject.toml`` was once built and uploaded by mistake
because an earlier version of this tool silently assumed the repo root
was the only package that could ever exist. It no longer assumes
anything - see :func:`verify_release_identity`, the safety check that
runs immediately before every upload.

Usage::

    python -m jetstan_cli.jetstan_deploy --package agent
    python -m jetstan_cli.jetstan_deploy --package cli --wait-seconds 60 --yes
    python -m jetstan_cli.jetstan_deploy --package agent --dry-run   # build + test only

What it does, in order, and why:

1. Reads the version from the target package's own ``pyproject.toml``.
2. Refuses to proceed if that exact version is already on PyPI - the
   single most common mistake made running these steps by hand this
   project's history: re-uploading a stale ``dist/`` or forgetting to
   bump the version first.
3. Runs the full monorepo test suite (all packages, not just the one
   being released - a release should never ship while anything else is
   red). A red suite blocks the release.
4. Rebuilds the target package's ``dist/`` from a clean slate, from
   *inside its own source directory* - never the repo root.
5. Verifies the built artifact's identity agrees with what was
   requested, at every layer (see :func:`verify_release_identity`).
   Any disagreement stops the release before twine ever runs.
6. Runs ``twine upload``. Credentials are entirely twine's own
   responsibility (``TWINE_USERNAME``/``TWINE_PASSWORD`` env vars,
   ``~/.pypirc``, or its normal interactive prompt) - this script never
   reads, stores, or touches them.
7. For ``--package agent`` only: waits (default 45s) for PyPI's index to
   propagate, then publishes ``{"type": "ota.available", "version":
   "<version>"}`` to the configured MQTT topic - the same message
   ``jetstan_agent/message_router.py`` already knows how to handle.
   ``--package cli`` has no OTA trigger (nothing on a device is waiting
   for a CLI update) and skips this step entirely.

This script performs real, hard-to-reverse actions (a public PyPI
upload; for the agent, an update pushed to every Pi listening on the
topic) - it is meant to be run directly by a person in their own
terminal, not automated into something that runs unattended without
review.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Three parents up from jetstan-cli/jetstan_cli/jetstan_deploy.py reaches
# the repo root - used only to *locate* each package's own directory
# below, never as a package source itself.
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_WAIT_SECONDS = 45
_PYPI_VERSION_URL = "https://pypi.org/pypi/{package}/{version}/json"

# MQTT credentials live in jetstan-agent/.env by convention (the same
# broker jetstan_agent itself connects to) - loaded directly, by path,
# rather than via `from jetstan_agent.config import ...`: jetstan-cli
# must never import jetstan_agent's code (independent, separately
# deployable packages - see jetstan-agent/pyproject.toml and
# jetstan-cli/pyproject.toml, each the sole source of truth for its own
# distribution). Reading the same plain env file by its conventional
# path is data sharing, not a code dependency. A no-op if the file
# doesn't exist, and never overrides a variable already set in the real
# environment - same convention every package's own config.py already
# follows for its own local .env.
load_dotenv(REPO_ROOT / "jetstan-agent" / ".env")


@dataclass(frozen=True)
class PackageTarget:
    """Everything needed to build and publish exactly one package -
    resolved once, explicitly, from :data:`PACKAGES`. Nothing in this
    module ever infers a source directory from the repo root."""

    name: str
    source_dir: Path

    @property
    def pyproject_path(self) -> Path:
        return self.source_dir / "pyproject.toml"

    @property
    def dist_dir(self) -> Path:
        return self.source_dir / "dist"

    @property
    def build_dir(self) -> Path:
        return self.source_dir / "build"

    @property
    def egg_info_dir(self) -> Path:
        return self.source_dir / f"{self.name.replace('-', '_')}.egg-info"

    @property
    def wheel_prefix(self) -> str:
        """The filename prefix a wheel for this package must start
        with, e.g. "jetstan_agent" - wheel filenames always normalize
        hyphens to underscores, distribution names don't."""
        return self.name.replace("-", "_")


PACKAGES: dict[str, PackageTarget] = {
    "agent": PackageTarget(name="jetstan-agent", source_dir=REPO_ROOT / "jetstan-agent"),
    "cli": PackageTarget(name="jetstan-cli", source_dir=REPO_ROOT / "jetstan-cli"),
    # jetstan_ev_software - the vehicle software payload, independently
    # versioned from both packages above. Deliberately does NOT trigger
    # publish_ota_message() below (that call is gated on target.name ==
    # "jetstan-agent"): a software release being published to PyPI and a
    # software release being pushed to a specific batch are two separate
    # actions (release vs. deploy - see cloud_logics/api/deploy.py's own
    # module comment) - `jetstan deploy --release X --batch Y` is what
    # notifies devices, not this script.
    "software": PackageTarget(name="jetstan_ev_software", source_dir=REPO_ROOT / "software"),
}


class DeployError(RuntimeError):
    """Raised when a deploy step fails; aborts every step after it."""


def read_version(target: PackageTarget) -> str:
    """Read ``[project].version`` from the target package's own pyproject.toml."""
    with target.pyproject_path.open("rb") as handle:
        data = tomllib.load(handle)
    return data["project"]["version"]


def _read_pyproject_name(pyproject_path: Path) -> str:
    with pyproject_path.open("rb") as handle:
        data = tomllib.load(handle)
    return data["project"]["name"]


def version_already_published(package_name: str, version: str) -> bool:
    """True if this exact version is already live on PyPI.

    A network hiccup here is treated as "can't confirm, don't block" -
    this check is a fast, friendly early warning, not the last line of
    defense. PyPI itself will still hard-reject a genuine duplicate
    upload at the ``twine upload`` step either way.
    """
    url = _PYPI_VERSION_URL.format(package=package_name, version=version)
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
    """Runs the full monorepo suite (root pyproject.toml's testpaths) -
    deliberately not scoped to just the target package: a release should
    never ship while anything else in the repo is red."""
    print("Running test suite...")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=REPO_ROOT)
    if result.returncode != 0:
        raise DeployError("Test suite failed; aborting deploy.")


def clean_and_build(target: PackageTarget) -> None:
    for path in (target.dist_dir, target.build_dir, target.egg_info_dir):
        if path.exists():
            shutil.rmtree(path)

    print(f"Building wheel for {target.name} from {target.source_dir}...")
    result = subprocess.run(
        [sys.executable, "-m", "build", "--wheel"], cwd=target.source_dir
    )
    if result.returncode != 0:
        raise DeployError("Build failed; aborting deploy.")


def verify_dist_matches_version(target: PackageTarget, version: str) -> Path:
    """Confirm exactly one wheel was built and it's the expected version.

    Guards against the exact failure hit by hand earlier in this
    project: a leftover wheel from a previous version sitting in
    ``dist/`` getting uploaded alongside (or instead of) the new one.
    """
    wheels = sorted(target.dist_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise DeployError(
            f"Expected exactly one wheel in {target.dist_dir}, found {len(wheels)}: "
            f"{[w.name for w in wheels]}"
        )
    if version not in wheels[0].name:
        raise DeployError(
            f"Built wheel {wheels[0].name} does not match expected version {version}."
        )
    return wheels[0]


def _read_wheel_metadata(wheel_path: Path) -> tuple[str, str]:
    """Return (Name, Version) exactly as embedded in the wheel's own
    METADATA file - never trust the filename alone (see this module's
    own incident history: a wheel built from the wrong pyproject.toml
    still had a filename that looked plausible)."""
    with zipfile.ZipFile(wheel_path) as archive:
        metadata_files = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if len(metadata_files) != 1:
            raise DeployError(
                f"Expected exactly one METADATA file in {wheel_path.name}, "
                f"found {len(metadata_files)}."
            )
        content = archive.read(metadata_files[0]).decode("utf-8")

    name = version = None
    for line in content.splitlines():
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Version:"):
            version = line.split(":", 1)[1].strip()
        if name and version:
            break

    if not name or not version:
        raise DeployError(f"Could not read Name/Version from {wheel_path.name}'s METADATA.")
    return name, version


def verify_release_identity(target: PackageTarget, expected_version: str, wheel_path: Path) -> None:
    """The critical cross-check (see this module's own docstring): the
    requested package, its pyproject.toml's own declared name, the
    wheel's embedded METADATA name/version, and the artifact filename
    must all agree. Any mismatch stops the release before twine ever
    sees the file - this is exactly the check that would have caught
    the original incident (a decoy pyproject.toml silently producing a
    same-named wheel) before it ever reached PyPI.
    """
    pyproject_name = _read_pyproject_name(target.pyproject_path)
    if pyproject_name != target.name:
        raise DeployError(
            f"Identity mismatch: {target.pyproject_path} declares name "
            f"'{pyproject_name}', expected '{target.name}'."
        )

    metadata_name, metadata_version = _read_wheel_metadata(wheel_path)
    if metadata_name != target.name:
        raise DeployError(
            f"Identity mismatch: {wheel_path.name}'s METADATA Name is "
            f"'{metadata_name}', expected '{target.name}'."
        )
    if metadata_version != expected_version:
        raise DeployError(
            f"Identity mismatch: {wheel_path.name}'s METADATA Version is "
            f"'{metadata_version}', expected '{expected_version}'."
        )

    expected_prefix = f"{target.wheel_prefix}-{expected_version}"
    if not wheel_path.name.startswith(expected_prefix):
        raise DeployError(
            f"Identity mismatch: filename {wheel_path.name} does not start "
            f"with expected '{expected_prefix}'."
        )

    print(
        f"Identity verified: package={target.name} version={expected_version} "
        f"artifact={wheel_path.name}"
    )


def twine_upload(wheel_path: Path) -> None:
    print(f"Uploading {wheel_path.name} to PyPI...")
    result = subprocess.run([sys.executable, "-m", "twine", "upload", str(wheel_path)])
    if result.returncode != 0:
        raise DeployError("twine upload failed; aborting before triggering any Pi.")


def wait_for_propagation(seconds: int) -> None:
    print(f"Waiting {seconds}s for PyPI's index to propagate...")
    time.sleep(seconds)


def _read_mqtt_config() -> tuple[str, int, str, str, str]:
    """Minimal, self-contained MQTT config for the OTA trigger publish -
    no import of jetstan_agent, just the same env vars by convention
    (see this module's own top-level load_dotenv call)."""
    host = os.environ.get("MQTT_HOST", "")
    username = os.environ.get("MQTT_USERNAME", "")
    password = os.environ.get("MQTT_PASSWORD", "")
    missing = [
        name
        for name, value in (("MQTT_HOST", host), ("MQTT_USERNAME", username), ("MQTT_PASSWORD", password))
        if not value
    ]
    if missing:
        raise DeployError(
            f"Cannot publish OTA trigger: missing {', '.join(missing)} "
            f"(check your local jetstan-agent/.env file)."
        )
    port = int(os.environ.get("MQTT_PORT", "8883"))
    topic = os.environ.get("MQTT_TOPIC", "jetstan/demo/update")
    return host, port, username, password, topic


def publish_ota_message(version: str) -> None:
    """Publish the OTA trigger message every subscribed Pi is listening for.

    Agent-only - see this module's own docstring on why ``--package cli``
    never reaches this function.
    """
    import paho.mqtt.publish as mqtt_publish

    host, port, username, password, topic = _read_mqtt_config()

    payload = json.dumps({"type": "ota.available", "version": version})
    print(f"Publishing OTA trigger to '{topic}' on {host}...")
    mqtt_publish.single(
        topic,
        payload=payload,
        hostname=host,
        port=port,
        auth={"username": username, "password": password},
        # default cert verification - matches jetstan_agent/mqtt.py's tls_set(). An
        # empty dict (not None) is what actually turns TLS on: paho's publish.single
        # only calls client.tls_set(**tls) when tls is not None, and tls_set()'s own
        # defaults require a verified cert - paho's type stub just doesn't reflect
        # that a bare {} is a valid TLSParameter, hence the ignore below.
        tls={},  # type: ignore[arg-type]
        # client_id intentionally left unset: paho auto-generates a unique
        # one-shot ID here. Reusing the agent's own client_id ("jetstan-agent")
        # would make the broker disconnect the *running* agent the moment
        # this one-shot publish connects - MQTT brokers drop the older
        # connection when a new one claims the same client_id.
    )
    print(f"OTA trigger published for version {version}.")


def _confirm(target: PackageTarget, version: str, wait_seconds: int) -> bool:
    trigger_note = f" (after a {wait_seconds}s wait, then triggering every connected Pi to upgrade)" if target.name == "jetstan-agent" else ""
    reply = input(f"About to publish {target.name} {version} to PyPI{trigger_note}. Continue? [y/N] ")
    return reply.strip().lower() in {"y", "yes"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jetstan-deploy", description=__doc__)
    parser.add_argument(
        "--package",
        required=True,
        choices=sorted(PACKAGES),
        help="Which package to release - never inferred, always explicit.",
    )
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=DEFAULT_WAIT_SECONDS,
        help=f"Seconds to wait after upload before triggering the OTA pull "
        f"(agent releases only; default: {DEFAULT_WAIT_SECONDS}).",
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
    target = PACKAGES[args.package]

    try:
        version = read_version(target)
        print(f"jetstan-deploy: package={target.name} version={version} source={target.source_dir}")

        if version_already_published(target.name, version):
            raise DeployError(
                f"{target.name} {version} is already on PyPI - bump the version in "
                f"{target.pyproject_path} first."
            )

        if not args.skip_tests:
            run_tests()

        clean_and_build(target)
        wheel_path = verify_dist_matches_version(target, version)
        print(f"Built {wheel_path.name}")
        verify_release_identity(target, version, wheel_path)

        if args.dry_run:
            print("--dry-run: stopping before upload/publish.")
            return 0

        if not args.yes and not _confirm(target, version, args.wait_seconds):
            print("Aborted.")
            return 1

        twine_upload(wheel_path)

        if target.name == "jetstan-agent":
            wait_for_propagation(args.wait_seconds)
            publish_ota_message(version)
    except DeployError as exc:
        print(f"Deploy failed: {exc}", file=sys.stderr)
        return 1

    print(f"Deploy of {target.name} {version} complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
