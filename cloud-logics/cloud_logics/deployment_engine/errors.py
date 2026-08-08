"""Business errors the deployment engine raises - pure, no infrastructure
exception types (psycopg errors, HTTP exceptions) ever escape ``service.py``
as these. ``cloud_logics/api/deploy.py`` is the one place that translates
these into HTTP status codes.
"""

from __future__ import annotations


class ReleaseNotFoundError(RuntimeError):
    """Raised when the requested release version is not published."""


class NoFiltersProvidedError(RuntimeError):
    """Raised when a deployment is requested with zero filters - a
    fleet-wide push by omission is far too easy to trigger by accident
    to allow silently; at least one filter is always required."""


class NoMatchingDevicesError(RuntimeError):
    """Raised when the given filters match zero devices."""
