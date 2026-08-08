"""Engineer-facing CLI for Jetstan fleet operations.

A standalone PyPI package with its own console script, ``jetstan``
(see ``cli.py``) - installable and publishable independently of the
root ``jetstan-agent`` distribution. Talks to the Control Plane
(``cloud-logics``) over HTTP only; it never talks to PostgreSQL or
MQTT directly, and contains no business logic of its own (see
``TECHNICAL.md``'s architecture design).

Phase 2.1: the ``jetstan`` command implements exactly ``--help``,
``--version``, and ``health``. ``jetstan_cli/commands/*.py`` remain
documented placeholders for future subcommands, not wired in yet.
``jetstan_deploy.py`` (a sibling module in this same package - the
working release tool, relocated here from the old top-level
``scripts/``) remains the canonical, working release tool, independent
of the ``jetstan`` command surface.
"""

from __future__ import annotations
