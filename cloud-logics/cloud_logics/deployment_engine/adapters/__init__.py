"""Concrete implementations of deployment_engine's ports.

Every file here imports a real infrastructure library (psycopg,
paho-mqtt, urllib) - that's the point: this is the only place in
``deployment_engine`` allowed to. ``service.py`` and ``domain.py`` never
import anything from this package; ``cloud_logics/api/deploy.py`` is the
one place that constructs these and hands them to
``service.DeploymentEngine`` as ports.
"""

from __future__ import annotations
