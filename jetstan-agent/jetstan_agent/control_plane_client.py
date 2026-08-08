"""Thin HTTP client for cloud-logics's Device Registry.

The only HTTP call jetstan_agent ever makes - MQTT remains the data
plane for everything else (see mqtt.py, message_router.py, untouched by
this module). Deliberately minimal: this package ships no business
logic, so this file only translates one provisioning call to JSON out,
JSON in, and raises a specific exception for ``provision.py`` to report
clearly. Never imports anything from ``cloud_logics`` - the two projects
are independently versioned and independently deployable, and communicate
only through this HTTP contract.

stdlib ``urllib`` rather than a new dependency (httpx, requests): this
package has never needed an HTTP client before, and one already exists
as precedent in this repo for exactly this "one-shot outbound call" shape
- see ``jetstan-cli/jetstan_cli/jetstan_deploy.py``'s
``version_already_published()``, which uses ``urllib.request`` for its
own single PyPI GET rather than pulling in a dependency for one call.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Loads variables from jetstan-agent/.env for local development - same
# anchored-to-__file__ pattern config.py already uses, and for the same
# reason (this module is one level under the jetstan-agent/ project root
# regardless of the calling process's cwd). A no-op in production, where
# systemd's EnvironmentFile= already populates the environment, and a
# no-op if no .env file exists.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logger = logging.getLogger(__name__)

_ENV_API = "JETSTAN_API"
_PROVISION_TIMEOUT_SECONDS = 15


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""


class ControlPlaneError(RuntimeError):
    """Raised when cloud-logics is unreachable or rejects the request."""


@dataclass(frozen=True)
class DeviceIdentity:
    device_uuid: str
    serial_number: str
    identity_hash: str


def get_api_base_url() -> str:
    """The Control Plane's base URL - required, never hardcoded.

    No default: a silent fallback to some baked-in local URL would fail
    confusingly against a real factory-floor deployment instead of
    failing clearly here (mirrors jetstan-cli's own
    ``config.get_api_base_url``, the same requirement on the same
    variable name, since both are HTTP clients of the same backend).
    """
    url = os.environ.get(_ENV_API)
    if not url:
        raise ConfigError(
            f"Missing required environment variable: {_ENV_API} "
            f"(e.g. {_ENV_API}=https://control-plane.jetstan.internal)"
        )
    return url.rstrip("/")


def provision_device(
    *,
    batch: str,
    division: str,
    subdivision: str,
    model: str,
    factory_id: str,
    hardware_fingerprint: dict[str, str],
    agent_version: str,
) -> DeviceIdentity:
    """Register this physical device with cloud-logics's Device Registry.

    Raises :class:`ControlPlaneError` on any failure - unreachable,
    timed out, or a non-2xx/malformed response. ``provision.py`` treats
    this as fatal and stops before touching the system: a device must
    never end up running with no identity recorded against it.
    """
    base_url = get_api_base_url()
    payload = json.dumps(
        {
            # "deployment_group" is cloud-logics's existing field name for
            # what jetstan-agent's CLI calls "batch" - see provision.py's
            # module docstring for why Phase 2 didn't rename it.
            "deployment_group": batch,
            "division": division,
            "subdivision": subdivision,
            "model": model,
            "factory_id": factory_id,
            "hardware_fingerprint": hardware_fingerprint,
            "agent_version": agent_version,
        }
    ).encode("utf-8")

    request = urllib.request.Request(
        f"{base_url}/devices/provision",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_PROVISION_TIMEOUT_SECONDS) as response:
            body = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise ControlPlaneError(
            f"cloud-logics rejected provisioning (HTTP {exc.code}): {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        raise ControlPlaneError(f"Cannot reach cloud-logics at {base_url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ControlPlaneError(
            f"cloud-logics did not respond within {_PROVISION_TIMEOUT_SECONDS}s"
        ) from exc
    except json.JSONDecodeError as exc:
        raise ControlPlaneError(f"cloud-logics returned a non-JSON response: {exc}") from exc

    try:
        return DeviceIdentity(
            device_uuid=body["device_uuid"],
            serial_number=body["serial_number"],
            identity_hash=body["identity_hash"],
        )
    except (KeyError, TypeError) as exc:
        raise ControlPlaneError(f"cloud-logics returned an unexpected response: {body!r}") from exc
