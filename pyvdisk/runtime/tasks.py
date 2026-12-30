"""Task runtime for the Agent Core.

This module is the single place where the *lifecycle* of a :class:`TaskRecord`
lives.  It deliberately keeps no private state: every read and write goes
through a :class:`TaskStore`, so the in-memory store used by tests and the
persistent CoreState store share exactly one behaviour.

Design rules
------------
* State changes always go through ``TaskRecord.transition()`` (task) and the
  small helpers below (steps / runs).  An illegal transition raises
  :class:`TaskRuntimeError` and leaves the stored task untouched, because the
  mutated copy is only persisted after every check has passed.
* Runs are the durable record of an attempt.  A step points at its current run
  through ``TaskStep.run_id`` and carries ``attempts`` so retries survive a
  restart.
* ``begin_step`` is idempotent per ``idempotency_key``: a replayed request
  returns the run that already exists instead of executing the step twice.
"""
from __future__ import annotations

import time
from dataclasses import fields
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from ..core.records import (
    STEP_STATES,
    RunAttempt,
    SchemaError,
    TaskRecord,
    TaskStep,
    new_id,
)

__all__ = [
    "TaskRuntimeError",
    "TaskStore",
    "InMemoryTaskStore",
    "TaskRuntime",
]

RUN_STATES = ("pending", "running", "succeeded", "failed", "cancelled")
_DONE_STEP_STATES = ("succeeded", "skipped")
_INTERRUPTED = "interrupted"


class TaskRuntimeError(RuntimeError):
    """An illegal task/step/run operation.

    Raised for unknown ids, wrong lifecycle states, non-ready steps, unknown
    dependencies and invalid task definitions.  The previously stored task is
    never modified when this is raised.
    """


def _now_ns() -> int:
    return time.time_ns()


def _check_checkpoint(value: str) -> str:
    if not isinstance(value, str):
        raise TaskRuntimeError("checkpoint must be a string")
    return value


def _copy_run(run: RunAttempt) -> RunAttempt:
    return RunAttempt.from_dict(run.to_dict())


def _copy_step(step: TaskStep) -> TaskStep:
    return TaskStep.from_dict(step.to_dict())


def _copy_task(task: TaskRecord) -> TaskRecord:
    return task.copy()


def _coerce_step(step: TaskStep) -> TaskStep:
    if isinstance(step, TaskStep):
        return _copy_step(step)
    if isinstance(step, dict):
        return TaskStep.from_dict(step)
    raise TaskRuntimeError("steps must be TaskStep instances, got {0!r}".format(type(step)))


@runtime_checkable
class TaskStore(Protocol):
    """Persistence boundary for tasks and run attempts.

    The persistent CoreState store and :class:`InMemoryTaskStore` implement the
    same six methods.  Implementations must return defensive copies.
    """

    def save_task(self, task: TaskRecord) -> TaskRecord:
        ...

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        ...

    def list_tasks(self, status: Optional[str] = None) -> List[TaskRecord]:
        ...

    def save_run(self, run: RunAttempt) -> RunAttempt:
        ...

    def get_run(self, run_id: str) -> Optional[RunAttempt]:
        ...

    def list_runs(self, task_id: Optional[str] = None) -> List[RunAttempt]:
        ...


class InMemoryTaskStore:
    """Dict-backed :class:`TaskStore` for tests and lightweight runtimes.

    Copies go in and copies come out, so callers can never mutate stored state
    by accident and two runtimes sharing one store observe the same values.
    """

    def __init__(self) -> None:
        self._tasks: Dict[str, TaskRecord] = {}
        self._runs: Dict[str, RunAttempt] = {}

    # -- tasks ---------------------------------------------------------------
    def save_task(self, task: TaskRecord) -> TaskRecord:
        if not isinstance(task, TaskRecord):
            raise TaskRuntimeError("save_task expects a TaskRecord")
        try:
            task.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid task: {0}".format(exc)) from exc
        stored = _copy_task(task)
        self._tasks[stored.task_id] = stored
        return _copy_task(stored)

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        task = self._tasks.get(task_id)
        return _copy_task(task) if task is not None else None

    def list_tasks(self, status: Optional[str] = None) -> List[TaskRecord]:
        return [
            _copy_task(task)
            for task in self._tasks.values()
            if status is None or task.status == status
        ]

    # -- runs ----------------------------------------------------------------
    def save_run(self, run: RunAttempt) -> RunAttempt:
        if not isinstance(run, RunAttempt):
            raise TaskRuntimeError("save_run expects a RunAttempt")
        try:
            run.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid run: {0}".format(exc)) from exc
        stored = _copy_run(run)
        self._runs[stored.run_id] = stored
        return _copy_run(stored)

    def get_run(self, run_id: str) -> Optional[RunAttempt]:
        run = self._runs.get(run_id)
        return _copy_run(run) if run is not None else None

    def list_runs(self, task_id: Optional[str] = None) -> List[RunAttempt]:
        return [
            _copy_run(run)
            for run in self._runs.values()
            if task_id is None or run.task_id == task_id
        ]


class TaskRuntime:
    """Owns the task lifecycle: create, plan, start, step runs, recover."""

    def __init__(self, store: TaskStore) -> None:
        if not isinstance(store, TaskStore):
            raise TaskRuntimeError("store must implement the TaskStore protocol")
        self.store = store

    # -- internal helpers ----------------------------------------------------
    def _require_task(self, task_id: str) -> TaskRecord:
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskRuntimeError("unknown task: {0}".format(task_id))
        return task

    @staticmethod
    def _require_step(task: TaskRecord, step_id: str) -> TaskStep:
        for step in task.steps:
            if step.step_id == step_id:
                return step
        raise TaskRuntimeError(
            "unknown step {0!r} in task {1!r}".format(step_id, task.task_id))

    @staticmethod
    def _transition(task: TaskRecord, target: str, source_event: str = "") -> TaskRecord:
        try:
            return task.transition(target, source_event)
        except SchemaError as exc:
            raise TaskRuntimeError(
                "illegal task transition {0} -> {1}: {2}".format(
                    task.status, target, exc)) from exc

    @staticmethod
    def _with_step(task: TaskRecord, step: TaskStep) -> TaskRecord:
        try:
            return task.with_step(step)
        except (SchemaError, KeyError) as exc:
            raise TaskRuntimeError("cannot update step: {0}".format(exc)) from exc

    @staticmethod
    def _require_running_step(task: TaskRecord, step: TaskStep) -> None:
        if step.status != "running":
            raise TaskRuntimeError(
                "step {0!r} is {1}, expected running".format(step.step_id, step.status))

    def _require_run(self, step: TaskStep, expected: str = "running") -> RunAttempt:
        if not step.run_id:
            raise TaskRuntimeError(
                "step {0!r} has no run_id".format(step.step_id))
        run = self.store.get_run(step.run_id)
        if run is None:
            raise TaskRuntimeError("unknown run: {0}".format(step.run_id))
        if run.status != expected:
            raise TaskRuntimeError(
                "run {0!r} is {1}, expected {2}".format(run.run_id, run.status, expected))
        return run

    @staticmethod
    def _save_run_with(run: RunAttempt, **changes) -> RunAttempt:
        nxt = _copy_run(run)
        known = {f.name for f in fields(nxt)}
        for key, value in changes.items():
            if key not in known:
                raise TaskRuntimeError("RunAttempt has no field {0!r}".format(key))
            setattr(nxt, key, value)
        nxt.updated_at_ns = _now_ns()
        nxt.version = run.version + 1
        try:
            nxt.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid run update: {0}".format(exc)) from exc
        return nxt

    @staticmethod
    def _save_step_with(step: TaskStep, **changes) -> TaskStep:
        nxt = _copy_step(step)
        known = {f.name for f in fields(nxt)}
        for key, value in changes.items():
            if key not in known:
                raise TaskRuntimeError("TaskStep has no field {0!r}".format(key))
            setattr(nxt, key, value)
        try:
            nxt.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid step update: {0}".format(exc)) from exc
        return nxt

    # -- task lifecycle ------------------------------------------------------
    def create_task(
        self,
        agent_id: str,
        goal: str,
        steps: List[TaskStep],
        priority: int = 50,
        task_id: Optional[str] = None,
        *,
        checkpoint: Optional[str] = None,
    ) -> TaskRecord:
        """Create a ``created`` task and persist it.

        The step graph is validated here: duplicate step ids, unknown
        dependencies and cycles are rejected before anything is stored.
        """
        if not isinstance(priority, int) or isinstance(priority, bool) or not 0 <= priority <= 100:
            raise TaskRuntimeError("priority must be an int in 0..100, got {0!r}".format(priority))
        task_id = task_id or new_id("task")
        if self.store.get_task(task_id) is not None:
            raise TaskRuntimeError("task already exists: {0}".format(task_id))
        try:
            copied_steps = [_coerce_step(step) for step in steps]
        except SchemaError as exc:
            raise TaskRuntimeError("invalid step: {0}".format(exc)) from exc
        task = TaskRecord(
            agent_id=agent_id,
            task_id=task_id,
            goal=goal,
            status="created",
            steps=copied_steps,
            priority=priority,
            source_event="task.create",
            checkpoint=None if checkpoint is None else _check_checkpoint(checkpoint),
        )
        try:
            task.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid task: {0}".format(exc)) from exc
        return self.store.save_task(task)

    def get(self, task_id: str) -> TaskRecord:
        return self._require_task(task_id)

    def plan(self, task_id: str) -> TaskRecord:
        task = self._require_task(task_id)
        planned = self._transition(task, "planned", "task.plan")
        return self.store.save_task(planned)

    def start(self, task_id: str) -> TaskRecord:
        task = self._require_task(task_id)
        running = self._transition(task, "running", "task.start")
        return self.store.save_task(running)

    def complete(self, task_id: str) -> TaskRecord:
        task = self._require_task(task_id)
        completed = self._transition(task, "completed", "task.complete")
        return self.store.save_task(completed)

    def fail(self, task_id: str, reason: str = "") -> TaskRecord:
        task = self._require_task(task_id)
        failed = self._transition(task, "failed", reason or "task.fail")
        return self.store.save_task(failed)

    def cancel(self, task_id: str) -> TaskRecord:
        task = self._require_task(task_id)
        cancelled = self._transition(task, "cancelled", "task.cancel")
        for step in cancelled.steps:
            if step.status == "running":
                run = self._require_run(step)
                self.store.save_run(self._save_run_with(
                    run, status="cancelled", finished_at_ns=_now_ns()))
                step.status = "cancelled"
        return self.store.save_task(cancelled)

    def save_checkpoint(
        self, task_id: str, checkpoint: str, *, expected_version: int,
        status: Optional[str] = None, append_steps: Optional[List[TaskStep]] = None,
    ) -> TaskRecord:
        """Persist host progress and optional new graph nodes in one task write.

        The host owns the opaque checkpoint format. Never replace existing
        steps, accept pre-completed work or reopen a terminal task here.
        """
        task = self._require_task(task_id)
        if task.version != expected_version:
            raise TaskRuntimeError("stale task version")
        if task.status not in ("running", "waiting"):
            raise TaskRuntimeError("checkpoint requires a running or waiting task")
        target = status if status is not None else task.status
        if target not in ("running", "waiting", "completed", "failed"):
            raise TaskRuntimeError("invalid checkpoint status")
        if target == task.status:
            work = task.copy()
            work.version += 1
            work.updated_at_ns = _now_ns()
        else:
            work = self._transition(task, target, "task.checkpoint")
        work.checkpoint = _check_checkpoint(checkpoint)
        for item in append_steps or ():
            step = _coerce_step(item)
            if (target != "running" or step.status != "pending" or step.attempts
                    or step.output_ref is not None or step.run_id is not None):
                raise TaskRuntimeError("can only append fresh pending steps to a running task")
            work.steps.append(step)
        if target == "completed" and any(s.status not in _DONE_STEP_STATES for s in work.steps):
            raise TaskRuntimeError("cannot complete a task with unfinished steps")
        if target == "failed" and any(s.status == "running" for s in work.steps):
            raise TaskRuntimeError("fail the running step first")
        try:
            work.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid checkpoint graph: {0}".format(exc)) from exc
        return self.store.save_task(work)

    # -- steps and runs ------------------------------------------------------
    def ready_steps(self, task_id: str) -> List[TaskStep]:
        """Steps that are ``pending|ready`` with every dependency satisfied."""
        return self._require_task(task_id).ready_steps()

    def _find_idempotent_run(self, task_id: str, key: Optional[str]) -> Optional[RunAttempt]:
        if not key:
            return None
        for run in self.store.list_runs(task_id=task_id):
            if run.idempotency_key == key:
                return run
        return None

    def begin_step(
        self,
        task_id: str,
        step_id: str,
        device_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> RunAttempt:
        """Start one attempt of a ready step and return its run."""
        task = self._require_task(task_id)
        step = self._require_step(task, step_id)

        # Replayed request: return the existing run, do not execute again.
        existing = self._find_idempotent_run(task_id, idempotency_key)
        if existing is not None:
            return existing

        if task.status != "running":
            raise TaskRuntimeError(
                "task {0!r} is {1}, expected running".format(task_id, task.status))
        if step.status not in ("pending", "ready"):
            raise TaskRuntimeError(
                "step {0!r} is {1}, expected pending or ready".format(step_id, step.status))
        ready_ids = [candidate.step_id for candidate in task.ready_steps()]
        if step_id not in ready_ids:
            raise TaskRuntimeError(
                "step {0!r} is not ready; ready steps: {1}".format(
                    step_id, ", ".join(ready_ids) or "none"))

        now = _now_ns()
        run = RunAttempt(
            run_id=new_id("run"),
            task_id=task_id,
            step_id=step_id,
            device_id=device_id if device_id is not None else step.target_device,
            status="running",
            attempt=step.attempts + 1,
            idempotency_key=idempotency_key,
            request_id=new_id("req"),
            created_at_ns=now,
            started_at_ns=now,
            updated_at_ns=now,
        )
        try:
            run.validate()
        except SchemaError as exc:
            raise TaskRuntimeError("invalid run: {0}".format(exc)) from exc

        new_step = self._save_step_with(
            step, status="running", run_id=run.run_id, attempts=step.attempts + 1)
        new_task = self._with_step(task, new_step)

        saved_run = self.store.save_run(run)
        self.store.save_task(new_task)
        return saved_run

    def complete_step(
        self,
        task_id: str,
        step_id: str,
        output_ref: Optional[str] = None,
        *,
        auto_complete: bool = True,
        checkpoint: Optional[str] = None,
    ) -> TaskRecord:
        """Settle one step with optional evidence, optionally leaving the graph open."""
        task = self._require_task(task_id)
        if task.status != "running" and not (task.status == "waiting" and not auto_complete):
            raise TaskRuntimeError(
                "task {0!r} is {1}, expected running".format(task_id, task.status))
        step = self._require_step(task, step_id)
        self._require_running_step(task, step)
        run = self._require_run(step)

        finished = self._save_run_with(
            run,
            status="succeeded",
            result_ref=output_ref if output_ref is not None else run.result_ref,
            finished_at_ns=_now_ns(),
        )
        new_step = self._save_step_with(
            step, status="succeeded", output_ref=output_ref)
        new_task = self._with_step(task, new_step)

        if checkpoint is not None:
            new_task.checkpoint = _check_checkpoint(checkpoint)
        if auto_complete and all(item.status in _DONE_STEP_STATES for item in new_task.steps):
            new_task = self._transition(new_task, "completed", "task.auto_complete")

        self.store.save_run(finished)
        return self.store.save_task(new_task)

    def fail_step(
        self,
        task_id: str,
        step_id: str,
        error_ref: Optional[str] = None,
        retry: bool = True,
        *,
        checkpoint: Optional[str] = None,
    ) -> TaskRecord:
        """Mark a running step failed, retrying it or failing the whole task."""
        task = self._require_task(task_id)
        if task.status != "running" and not (task.status == "waiting" and not retry):
            raise TaskRuntimeError(
                "task {0!r} is {1}, expected running".format(task_id, task.status))
        step = self._require_step(task, step_id)
        self._require_running_step(task, step)
        run = self._require_run(step)

        finished = self._save_run_with(
            run,
            status="failed",
            error_ref=error_ref,
            finished_at_ns=_now_ns(),
        )
        can_retry = bool(retry) and step.attempts <= step.max_retries

        if can_retry:
            new_step = self._save_step_with(step, status="pending", run_id=None)
            new_task = self._with_step(task, new_step)
        else:
            new_step = self._save_step_with(step, status="failed")
            new_task = self._with_step(task, new_step)
            new_task = self._transition(new_task, "failed", "task.step_failed")

        if checkpoint is not None:
            new_task.checkpoint = _check_checkpoint(checkpoint)
        self.store.save_run(finished)
        return self.store.save_task(new_task)

    # -- recovery ------------------------------------------------------------
    def recover(self, task_id: str) -> TaskRecord:
        """Recover a task after an interrupted runtime.

        Every ``running`` run becomes ``failed`` with ``error_ref='interrupted'``
        and its step goes back to ``pending`` with ``attempts`` unchanged.  The
        task ends up ``running`` (``failed`` tasks pass through ``recovering``),
        ready to retry those steps.
        """
        task = self._require_task(task_id)

        # Validate the task-level transitions first so a bad call changes nothing.
        work = task
        if work.status == "failed":
            work = self._transition(work, "recovering", "task.recover")
            work = self._transition(work, "running", "task.recover")
        elif work.status == "recovering":
            work = self._transition(work, "running", "task.recover")
        elif work.status != "running":
            raise TaskRuntimeError(
                "cannot recover task in state {0!r}".format(work.status))

        interrupted_runs = [
            run for run in self.store.list_runs(task_id=task_id) if run.status == "running"
        ]
        recovered_runs: List[RunAttempt] = []
        for run in interrupted_runs:
            recovered_runs.append(self._save_run_with(
                run,
                status="failed",
                error_ref=_INTERRUPTED,
                finished_at_ns=_now_ns(),
            ))

        # Any step left in ``running`` is by definition unfinished work: its run
        # may already be terminal (e.g. a crash between ``fail_step`` and the
        # step update), so reset by step state rather than by run state alone.
        for step in list(work.steps):
            if step.status == "running":
                work = self._with_step(
                    work, self._save_step_with(step, status="pending", run_id=None))

        for run in recovered_runs:
            self.store.save_run(run)
        return self.store.save_task(work)

    # -- introspection -------------------------------------------------------
    def snapshot(self, task_id: str) -> Dict[str, Any]:
        """A compact, serialisable view of task progress."""
        task = self._require_task(task_id)
        step_counts = {state: 0 for state in STEP_STATES}
        for step in task.steps:
            step_counts[step.status] = step_counts.get(step.status, 0) + 1
        run_counts = {state: 0 for state in RUN_STATES}
        runs = self.store.list_runs(task_id=task_id)
        for run in runs:
            run_counts[run.status] = run_counts.get(run.status, 0) + 1
        return {
            "task_id": task.task_id,
            "status": task.status,
            "step_counts": step_counts,
            "steps_total": len(task.steps),
            "run_counts": run_counts,
            "runs_total": len(runs),
            "ready_steps": [step.step_id for step in task.ready_steps()],
            "checkpoint": task.checkpoint,
        }

    def runs(self, task_id: str) -> List[RunAttempt]:
        """All runs of a task, oldest first (insertion order)."""
        self._require_task(task_id)
        return self.store.list_runs(task_id=task_id)
