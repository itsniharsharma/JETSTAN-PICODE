"""HTTP transport for the Control Plane.

Only health checks exist in this phase (see ``health.py``). Every
future business endpoint (devices, deployment groups, releases,
deployments - see ``TECHNICAL.md``'s architecture design) is a router
added here later, translating HTTP in/out of the (still-empty)
business-logic modules; none of that logic lives in this package.
"""

from __future__ import annotations
