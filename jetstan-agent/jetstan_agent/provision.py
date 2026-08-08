"""``jetstan-agent provision``: manufacturing-time device provisioning.

Runs once per physical device, at manufacturing/first-boot time - the
command a production-line engineer runs over SSH right after
``pip install jetstan-agent``. Composes three already-independent pieces
into the sequence that command needs:

1. Hardware identity (``fingerprint.py``).
2. Registration with cloud-logics's Device Registry
   (``control_plane_client.py``, HTTP-only - this module never imports
   anything from ``cloud_logics``).
3. The existing systemd/venv setup (``installer.py``, entirely reused,
   not modified - see ``main()`` below).

No business logic lives here: every decision (does this batch exist, is
this device new or already known) belongs to cloud-logics. This module
only sequences the calls and reports the outcome. Registration happens
first and the local system is never touched if it fails - a device must
never end up running with no identity recorded against it.

Any argument this command doesn't recognize (``--mqtt-host``,
``--mqtt-username``, ``--mqtt-password``, ...) is passed straight through
to ``installer.main()`` unchanged, so provisioning supports exactly the
same credential options ``jetstan-agent-install`` already does, without
this module redeclaring a single one of them.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from jetstan_agent import installer
from jetstan_agent._atomic_write import atomic_write
from jetstan_agent.control_plane_client import ConfigError, ControlPlaneError, provision_device
from jetstan_agent.fingerprint import generate_hardware_fingerprint
from jetstan_agent.logger import configure_logging
from jetstan_agent.updater import current_version

logger = logging.getLogger(__name__)

DEVICE_METADATA_FILENAME = "device.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jetstan-agent provision",
        description=(
            "Register this device with cloud-logics's Device Registry, then "
            "install and start jetstan-agent exactly as `jetstan-agent-install` "
            "would. Any argument this command doesn't recognize (e.g. "
            "--mqtt-host/--mqtt-username/--mqtt-password) is passed straight "
            "through to the installer unchanged."
        ),
    )
    parser.add_argument("--batch", required=True, help="Manufacturing batch id, e.g. MFG-20260807-L01.")
    parser.add_argument("--division", required=True, help="Division code, e.g. PB.")
    parser.add_argument("--subdivision", required=True, help="Subdivision code, e.g. PB-LDH.")
    parser.add_argument("--model", required=True, help="Product model, e.g. Activa-E.")
    parser.add_argument(
        "--factory-id",
        required=True,
        dest="factory_id",
        help="Human-assigned factory identifier, e.g. PB-LDH-L01-000001.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args, installer_argv = build_parser().parse_known_args(argv)

    try:
        identity = _register_device(args)
    except (ConfigError, ControlPlaneError) as exc:
        logger.error("Provisioning failed: %s", exc)
        return 1

    logger.info(
        "Registered with cloud-logics: device_uuid=%s serial_number=%s",
        identity.device_uuid,
        identity.serial_number,
    )

    install_result = installer.main(installer_argv)
    if install_result != 0:
        return install_result

    _store_manufacturing_metadata(args, identity)
    logger.info("Provisioning complete.")
    return 0


def _register_device(args: argparse.Namespace):
    fingerprint = generate_hardware_fingerprint()
    return provision_device(
        batch=args.batch,
        division=args.division,
        subdivision=args.subdivision,
        model=args.model,
        factory_id=args.factory_id,
        hardware_fingerprint=fingerprint,
        agent_version=current_version() or "unknown",
    )


def _store_manufacturing_metadata(args: argparse.Namespace, identity) -> None:
    """Best-effort local record of this device's manufacturing identity.

    Not read by anything today - cloud-logics is the source of truth
    (see this module's docstring). Written for the same reason
    ``agent.env`` is human-readable on the device: an operator debugging
    a unit on the factory floor shouldn't need network access to
    cloud-logics to answer "what is this device." A failure here must
    not undo an already-successful ``installer.main()`` run - the same
    best-effort, non-fatal contract ``updater.py``'s own marker writes
    already use.

    Looks up ``installer.ETC_DIR`` at call time, not at import time: this
    module's own tests (and any future caller) redirect that path the
    same way ``test_installer.py`` already does, and a value captured at
    import time would silently ignore that redirection.
    """
    path = installer.ETC_DIR / DEVICE_METADATA_FILENAME
    payload = {
        "device_uuid": identity.device_uuid,
        "serial_number": identity.serial_number,
        "batch": args.batch,
        "division": args.division,
        "subdivision": args.subdivision,
        "model": args.model,
        "factory_id": args.factory_id,
    }
    try:
        atomic_write(path, json.dumps(payload, indent=2) + "\n")
    except OSError:
        logger.exception("Failed to write %s; provisioning still succeeded.", path)


if __name__ == "__main__":
    sys.exit(main())
