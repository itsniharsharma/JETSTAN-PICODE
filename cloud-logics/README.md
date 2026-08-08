# cloud-logics — Jetstan Control Plane

The Control Plane is Jetstan's internal orchestration backend. It is
**not** a web application, **not** a dashboard, and **not**
customer-facing — `jetstan-cli` and `jetstan-agent` are its only
clients, and PostgreSQL is the only source of truth it maintains (see
`TECHNICAL.md` at the repo root for the full architecture design).

**Phase 2.1 status:** this is an infrastructure skeleton only. It
exposes health checks and manages a PostgreSQL connection pool. There
is no schema, no business logic, and no API beyond `/health` yet —
`deployment_groups/`, `releases/`, `identity/`, `messaging/`, and
`validation/` remain empty, documented placeholders for future PRs.

## Layout

```
cloud-logics/
    cloud_logics/
        main.py              ASGI app (FastAPI instance + lifespan wiring)
        __main__.py          `python -m cloud_logics` entry point
        api/                 HTTP routers (health checks only, so far)
        core/                logging, centralized error handling, DI providers
        config/              environment-variable-driven settings
        db/                  PostgreSQL connection-pool management (no queries)
        deployment_groups/   \
        releases/             \  empty placeholders — future business logic
        identity/             /
        messaging/            /
        validation/          /
    tests/
    pyproject.toml
    .env.example
```

`cloud_logics` (not `app`) is the actual package name, matching the
`<hyphenated-dir>/<underscore_package>` convention every other package
in this monorepo already uses (`jetstan-agent/jetstan_agent`,
`jetstan-cli/jetstan_cli`).

## Running locally

```bash
cd cloud-logics
python -m venv .venv
.venv\Scripts\activate        # Windows; use `source .venv/bin/activate` on Linux/macOS
pip install -e ".[dev]"

cp .env.example .env          # then fill in POSTGRES_* — see below
python -m cloud_logics
```

Equivalently:

```bash
uvicorn cloud_logics.main:app --reload
```

You need a reachable PostgreSQL instance (local, Docker, or a real
one) with the credentials filled into `.env`. The service **will**
start even if PostgreSQL is temporarily unreachable — see
"Why two health endpoints," below — but `POSTGRES_HOST`,
`POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` must all be
*set* or the process refuses to start at all (`ConfigError`), the same
fail-fast-on-missing-config behavior `jetstan-agent` already uses for
its own MQTT settings.

## Verifying it's working

```bash
curl http://localhost:8000/health
# {"status": "healthy"}

curl http://localhost:8000/health/database
# {"status": "healthy"}   (200) if PostgreSQL is reachable
# {"status": "unhealthy"} (503) if it is not
```

## Why two health endpoints

`GET /health` answers "is the process up." `GET /health/database`
answers "can it currently reach PostgreSQL." These are deliberately
independent facts: a PostgreSQL outage should be something this
service can *report*, not something that prevents it from running at
all — the connection pool is opened in the background at startup
(`wait=False`) rather than blocking process startup on a successful
connection.

## Testing

```bash
cd cloud-logics
pip install -e ".[dev]"
pytest
```

Standalone — this suite doesn't depend on `jetstan-agent`,
`jetstan-cli`, or `software`, and isn't part of the root package's own
`pytest` run (`cloud-logics` is never bundled into the OTA wheel those
tests build).

## Local → Lambda, without a rewrite

`cloud_logics/main.py`'s `app` is a plain ASGI object with no
knowledge of how it's being run. Locally, `__main__.py` hands it to
`uvicorn`. Nothing about that coupling is required: a later PR can add
a one-file Lambda handler (`Mangum(app)`, not written here — out of
scope for this PR) without changing anything under `api/`, `core/`,
`config/`, or `db/`. That's the reason `main.py` and `__main__.py` are
two separate files instead of one.
