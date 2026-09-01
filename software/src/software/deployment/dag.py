"""A small, generic dependency-graph task runner.

Deliberately knows nothing about Arduino, boards, or firmware - it just
runs named :class:`Task` objects in dependency order. See ``pipeline.py``
for what this project actually registers.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Literal, Sequence

logger = logging.getLogger(__name__)

TaskStatus = Literal["success", "failed", "skipped"]


class DagError(RuntimeError):
    """A structural problem with the task graph itself (bad ref, cycle).

    Raised before any task runs - never as a result of a task failing.
    """


@dataclass(frozen=True)
class Task:
    """One unit of work in the deployment pipeline.

    ``run`` should raise on failure (it's caught and logged per-task,
    same "log it, don't crash the runner" contract as the rest of this
    codebase). ``critical=False`` lets downstream tasks proceed even if
    this one fails; ``critical=True`` (the default) marks every task
    that (transitively) depends on it as skipped instead.

    ``run`` may optionally return a short string describing what
    actually happened (e.g. "compiled" vs "skipped: source unchanged"),
    captured into the resulting ``TaskOutcome.detail`` on success. A
    task returning ``None`` behaves exactly as before - this is additive,
    not required. Exists because "didn't raise" and "genuinely did the
    work" are different facts a caller may need to tell apart (see
    ``software/deployment/pipeline.py``'s Arduino tasks) - ``dag.py``
    itself still has no idea what any of that means.
    """

    name: str
    run: Callable[[], "str | None"]
    depends_on: tuple[str, ...] = ()
    critical: bool = True


@dataclass(frozen=True)
class TaskOutcome:
    name: str
    status: TaskStatus
    detail: str = ""


@dataclass(frozen=True)
class DagResult:
    outcomes: list[TaskOutcome] = field(default_factory=list)

    @property
    def all_succeeded(self) -> bool:
        return all(outcome.status == "success" for outcome in self.outcomes)


def run_dag(tasks: Sequence[Task]) -> DagResult:
    """Run ``tasks`` in dependency order.

    Raises :class:`DagError` immediately (before running anything) if a
    task depends on an unknown name or the graph has a cycle. Otherwise
    always returns a :class:`DagResult` - individual task failures never
    propagate out of this function.
    """
    ordered = _topological_order(tasks)

    outcomes: list[TaskOutcome] = []
    blocked: set[str] = set()

    for task in ordered:
        blocking_dep = next((dep for dep in task.depends_on if dep in blocked), None)
        if blocking_dep is not None:
            logger.warning(
                "Task '%s' skipped: dependency '%s' did not succeed.", task.name, blocking_dep
            )
            outcomes.append(
                TaskOutcome(task.name, "skipped", f"dependency '{blocking_dep}' did not succeed")
            )
            blocked.add(task.name)
            continue

        logger.info("Task '%s' started", task.name)
        try:
            detail = task.run()
        except Exception as exc:  # noqa: BLE001 - a task's failure must not crash the runner
            logger.error("Task '%s' failed: %s", task.name, exc)
            outcomes.append(TaskOutcome(task.name, "failed", str(exc)))
            if task.critical:
                blocked.add(task.name)
            continue

        logger.info("Task '%s' completed%s", task.name, f" ({detail})" if detail else "")
        outcomes.append(TaskOutcome(task.name, "success", detail or ""))

    return DagResult(outcomes=outcomes)


def _topological_order(tasks: Sequence[Task]) -> list[Task]:
    """Kahn's algorithm, with sorted tie-breaking for deterministic output."""
    names = [task.name for task in tasks]
    duplicates = {name for name in names if names.count(name) > 1}
    if duplicates:
        raise DagError(f"Duplicate task name(s): {', '.join(sorted(duplicates))}.")

    by_name = {task.name: task for task in tasks}
    for task in tasks:
        for dep in task.depends_on:
            if dep not in by_name:
                raise DagError(f"Task '{task.name}' depends on unknown task '{dep}'.")

    in_degree = {task.name: 0 for task in tasks}
    children: dict[str, list[str]] = {task.name: [] for task in tasks}
    for task in tasks:
        for dep in task.depends_on:
            children[dep].append(task.name)
            in_degree[task.name] += 1

    ready = deque(sorted(name for name, degree in in_degree.items() if degree == 0))
    ordered_names: list[str] = []
    while ready:
        name = ready.popleft()
        ordered_names.append(name)
        for child in sorted(children[name]):
            in_degree[child] -= 1
            if in_degree[child] == 0:
                ready.append(child)

    if len(ordered_names) != len(tasks):
        raise DagError("Cycle detected in task dependencies.")

    return [by_name[name] for name in ordered_names]
