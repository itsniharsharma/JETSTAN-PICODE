"""PostgreSQL connection management for the Control Plane.

``connection.py`` owns the connection pool lifecycle - nothing else.
No ORM, no tables, no queries beyond the one trivial round-trip used
to answer "can we reach PostgreSQL" (see ``api/health.py``). Actual
schema and query logic are out of scope until a later PR introduces
real tables to read and write.
"""

from __future__ import annotations
