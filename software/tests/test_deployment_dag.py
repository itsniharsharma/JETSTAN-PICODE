"""Tests for software.deployment.dag."""

from __future__ import annotations

import pytest

from software.deployment.dag import DagError, Task, run_dag


def test_tasks_run_in_dependency_order() -> None:
    call_order: list[str] = []

    result = run_dag(
        [
            Task(name="b", run=lambda: call_order.append("b"), depends_on=("a",)),
            Task(name="a", run=lambda: call_order.append("a")),
        ]
    )

    assert call_order == ["a", "b"]
    assert [o.status for o in result.outcomes] == ["success", "success"]
    assert result.all_succeeded is True


def test_independent_tasks_both_run() -> None:
    call_order: list[str] = []

    run_dag(
        [
            Task(name="a", run=lambda: call_order.append("a")),
            Task(name="b", run=lambda: call_order.append("b")),
        ]
    )

    assert set(call_order) == {"a", "b"}


def test_critical_failure_skips_dependents() -> None:
    called: list[str] = []

    def _fail():
        raise RuntimeError("boom")

    result = run_dag(
        [
            Task(name="a", run=_fail, critical=True),
            Task(name="b", run=lambda: called.append("b"), depends_on=("a",)),
        ]
    )

    assert called == []
    statuses = {o.name: o.status for o in result.outcomes}
    assert statuses["a"] == "failed"
    assert statuses["b"] == "skipped"
    assert result.all_succeeded is False


def test_non_critical_failure_does_not_block_dependents() -> None:
    called: list[str] = []

    def _fail():
        raise RuntimeError("boom")

    result = run_dag(
        [
            Task(name="a", run=_fail, critical=False),
            Task(name="b", run=lambda: called.append("b"), depends_on=("a",)),
        ]
    )

    assert called == ["b"]
    statuses = {o.name: o.status for o in result.outcomes}
    assert statuses["a"] == "failed"
    assert statuses["b"] == "success"


def test_task_exception_does_not_propagate_out_of_run_dag() -> None:
    result = run_dag([Task(name="a", run=lambda: (_ for _ in ()).throw(ValueError("bad")))])

    assert result.outcomes[0].status == "failed"
    assert "bad" in result.outcomes[0].detail


def test_duplicate_task_names_raise_dag_error_before_running_anything() -> None:
    called: list[str] = []

    with pytest.raises(DagError, match="Duplicate task name"):
        run_dag(
            [
                Task(name="a", run=lambda: called.append("a1")),
                Task(name="a", run=lambda: called.append("a2")),
            ]
        )

    assert called == []


def test_unknown_dependency_raises_dag_error_before_running_anything() -> None:
    called: list[str] = []

    with pytest.raises(DagError, match="unknown task"):
        run_dag([Task(name="a", run=lambda: called.append("a"), depends_on=("nonexistent",))])

    assert called == []


def test_cycle_raises_dag_error_before_running_anything() -> None:
    called: list[str] = []

    with pytest.raises(DagError, match="Cycle"):
        run_dag(
            [
                Task(name="a", run=lambda: called.append("a"), depends_on=("b",)),
                Task(name="b", run=lambda: called.append("b"), depends_on=("a",)),
            ]
        )

    assert called == []


def test_empty_dag_returns_empty_result() -> None:
    result = run_dag([])
    assert result.outcomes == []
    assert result.all_succeeded is True


def test_task_return_value_is_captured_as_the_success_detail() -> None:
    """A task can optionally report what it actually did (e.g. "compiled"
    vs "skipped: unchanged") - "didn't raise" and "genuinely did the
    work" are different facts a caller may need to tell apart."""
    result = run_dag([Task(name="a", run=lambda: "compiled: firmware.hex")])

    assert result.outcomes[0].status == "success"
    assert result.outcomes[0].detail == "compiled: firmware.hex"


def test_task_returning_none_still_has_an_empty_detail() -> None:
    result = run_dag([Task(name="a", run=lambda: None)])

    assert result.outcomes[0].status == "success"
    assert result.outcomes[0].detail == ""
