"""The Jetstan Control Plane - internal orchestration backend.

Not a web application, not a dashboard, not customer-facing. It is the
only thing that ever talks to PostgreSQL; ``jetstan-cli`` and
``jetstan-agent`` are its only clients, and neither talks to Postgres
directly (see ``TECHNICAL.md``'s architecture section).

Phase 2.1: this package is now a standalone, runnable backend service
(``python -m cloud_logics`` / ``uvicorn cloud_logics.main:app``) with a
health surface and a PostgreSQL connection layer - see ``api/``,
``core/``, ``config/``, and ``db/``. It still contains no business
logic: ``deployment_groups/``, ``releases/``, ``identity/``,
``messaging/``, and ``validation/`` remain empty, documented
placeholders, exactly as they were - that is deliberately out of scope
for this PR.
"""

from __future__ import annotations
