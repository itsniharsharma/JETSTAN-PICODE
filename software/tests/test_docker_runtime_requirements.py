"""Guards docker-runtime-requirements.txt against drifting from
pyproject.toml's own `dependencies` list.

The Dockerfile's runtime stage installs from this file, separately from
and before the built wheel, precisely to make dependency installation
cacheable across application-only changes (see the Dockerfile's own
comment on that layer). Duplicating the pins is only safe as long as
something keeps them identical - this is that something, the same
pattern already used for PYSERIAL_REQUIREMENT in
software/deployment/dependencies.py.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

_SOFTWARE_DIR = Path(__file__).resolve().parent.parent
_REQUIREMENTS_PATH = _SOFTWARE_DIR / "docker-runtime-requirements.txt"


def _parsed_requirements() -> list[str]:
    lines = _REQUIREMENTS_PATH.read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


def test_docker_requirements_file_exists() -> None:
    assert _REQUIREMENTS_PATH.is_file()


def test_docker_requirements_match_pyproject_dependencies_exactly() -> None:
    pyproject = tomllib.loads((_SOFTWARE_DIR / "pyproject.toml").read_text())
    declared = pyproject["project"]["dependencies"]

    assert set(_parsed_requirements()) == set(declared)


def test_docker_requirements_has_no_duplicate_or_blank_pins() -> None:
    pins = _parsed_requirements()

    assert len(pins) == len(set(pins))
    assert all("==" in pin for pin in pins)
