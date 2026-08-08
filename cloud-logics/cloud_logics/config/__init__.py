"""Configuration for the Control Plane - environment variables only.

No hardcoded hosts, ports, or credentials anywhere in this service;
every tunable value is read here (see ``settings.py``) so the same
code runs unmodified across a developer's machine, CI, and a future
Lambda deployment - only the environment changes.
"""

from __future__ import annotations
