"""Tests for cloud_logics.deployment_engine.adapters.postgres_device_selector.

``build_query`` is pure (no I/O) - tested directly, no database or
mocking involved, proving the composable-AND-filter logic is correct on
its own terms.
"""

from __future__ import annotations

from datetime import datetime, timezone

from cloud_logics.deployment_engine.adapters.postgres_device_selector import build_query
from cloud_logics.deployment_engine.domain import DeploymentFilters


def test_single_filter_produces_one_condition() -> None:
    query, params = build_query(DeploymentFilters(batch="QA"))

    assert "WHERE cb.name = %s" in query
    assert params == ["QA"]


def test_multiple_filters_are_composed_with_and() -> None:
    query, params = build_query(
        DeploymentFilters(batch="QA", division="PB", model="Activa-E")
    )

    assert "cb.name = %s" in query
    assert "d.division = %s" in query
    assert "d.model = %s" in query
    assert query.count(" AND ") == 2
    assert params == ["QA", "PB", "Activa-E"]


def test_every_filter_field_maps_to_the_correct_column() -> None:
    when = datetime(2026, 8, 1, tzinfo=timezone.utc)
    query, params = build_query(
        DeploymentFilters(
            batch="QA", division="PB", subdivision="PB-LDH", model="Activa-E", manufactured_after=when
        )
    )

    assert "cb.name = %s" in query
    assert "d.division = %s" in query
    assert "d.subdivision = %s" in query
    assert "d.model = %s" in query
    assert "d.created_at >= %s" in query
    assert params == ["QA", "PB", "PB-LDH", "Activa-E", when]


def test_batch_filter_matches_current_batch_not_manufacturing_batch() -> None:
    """Targeting is an operational decision (see the adapter's own
    docstring) - the join alias `cb` (current batch), not `deployment_group_id`
    directly, is what --batch must resolve against."""
    query, _ = build_query(DeploymentFilters(batch="QA"))

    assert "cb.name = %s" in query
    assert "deployment_group_id = %s" not in query


def test_no_filters_produces_no_where_clause() -> None:
    """Defensive only - service.py always rejects empty filters before
    this ever runs (see build_query's own comment)."""
    query, params = build_query(DeploymentFilters())

    assert "WHERE" not in query
    assert params == []
