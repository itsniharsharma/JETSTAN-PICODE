"""jetstan-cli subcommand implementations.

``batch.py``, ``deploy.py``, and ``release.py`` are wired into the
``jetstan`` command (see ``cli.py``) and fully implemented.
``deployment.py`` and ``publish.py`` remain documented placeholders -
each raises ``NotImplementedError`` and will eventually call into the
corresponding ``cloud_logics`` module once that package has the
business logic to back it (see each module's own docstring).
"""

from __future__ import annotations
