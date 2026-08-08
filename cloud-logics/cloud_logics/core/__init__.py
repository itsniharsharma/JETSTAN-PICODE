"""Cross-cutting infrastructure for the Control Plane.

Logging, centralized error handling, and dependency-injection wiring -
plumbing every future module will share, not business logic itself.
"""

from __future__ import annotations
