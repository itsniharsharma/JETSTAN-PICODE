"""The deployment engine - Jetstan's decision-making core for software
rollout.

v1 scope is deliberately narrow: validate a release, resolve devices
via metadata filters, publish the MQTT deployment event, report success
or failure. Nothing is persisted - no deployment log, registry, or
history (see ``service.py``'s own docstring for why, and what it would
take to add one back later).

Ports-and-adapters, deliberately: ``domain.py``, ``ports.py``, and
``service.py`` import nothing but the standard library and each other -
no FastAPI, no psycopg, no paho-mqtt, no ``urllib``. Every real-world
dependency (PyPI, PostgreSQL for device selection, MQTT) is defined
here only as a ``Protocol`` in ``ports.py`` and implemented separately,
in ``adapters/``. ``cloud_logics/api/deploy.py`` is the one place
concrete adapters get wired into the engine - the composition root, and
the only file that would need to change if cloud-logics's host ever
moved from FastAPI to AWS Lambda or a background worker: the business
logic wouldn't need to know.
"""

from __future__ import annotations
