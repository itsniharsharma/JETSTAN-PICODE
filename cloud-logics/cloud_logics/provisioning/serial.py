"""Serial-number formatting.

Pure string formatting, kept separate from allocation (see
``repository.py``'s ``allocate_serial_number``, which owns the atomic
counter increment): this half has no database dependency and is
trivially unit-testable on its own.
"""

from __future__ import annotations

_SERIAL_DIGITS = 6


def format_serial(group_name: str, number: int) -> str:
    """``format_serial("pilot-a", 1)`` -> ``"pilot-a-000001"``."""
    return f"{group_name}-{number:0{_SERIAL_DIGITS}d}"
