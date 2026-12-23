"""Recovery: interrupted runs are retried, settled work is never repeated."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from pyvdisk.core.records import TaskStep
from pyvdisk.runtime.dispatch import DispatchError, Dispatcher
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime

from test_action_dispatch import FakeTransport


@pytest.fixture()
def runtime() -> TaskRuntime:
    return TaskRuntime(InMemoryTaskStore())


def make_task(runtime: TaskRuntime, steps: List[TaskStep]) -> str:
    task = runtime.create_task("agent.test", "recovery fixture", steps)
    runtime.plan(task.task_id)
    runtime.start(task.task_id)
    return task.task_id


def test_resume_finishes_interrupted_task(runtime: TaskRuntime) -> None:
    steps = [
        TaskStep(step_id="a", capability="shell"),
        TaskStep(step_id="b", capability="http", depends_on=["a"]),
    ]
    task_id = make_task(runtime, steps)
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    first = dispatcher.dispatch_step(task_id, "a")
    assert first.status == "running"

    # Crash: step b's run starts but its result never arrives.
    interrupted_run = runtime.begin_step(task_id, "b", device_id="dev-b")
    assert interrupted_run.status == "running"

    result = dispatcher.resume(task_id)

    assert result.status == "completed"
    assert result.steps_executed == 1
    assert result.last_error is None
    assert result.runs == [runtime.get(task_id).step("b").run_id]
    # a ran once, b ran once (after recovery): the settled step was not repeated.
    assert transport.capabilities == ["shell", "http"]
    task = runtime.get(task_id)
    assert [step.status for step in task.steps] == ["succeeded", "succeeded"]

    runs = runtime.store.list_runs(task_id=task_id)
    recovered = [run for run in runs if run.error_ref == "interrupted"]
    assert len(recovered) == 1
    assert recovered[0].run_id == interrupted_run.run_id
    assert recovered[0].status == "failed"
    assert len(runs) == 3  # a, interrupted b, retried b


def test_resume_retries_the_interrupted_step_itself(runtime: TaskRuntime) -> None:
    steps = [
        TaskStep(step_id="a", capability="shell"),
        TaskStep(step_id="b", capability="http", depends_on=["a"]),
    ]
    task_id = make_task(runtime, steps)
    runtime.begin_step(task_id, "a", device_id="dev-a")  # crash before any call
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    result = dispatcher.resume(task_id)

    assert result.status == "completed"
    assert result.steps_executed == 2
    assert transport.capabilities == ["shell", "http"]
    assert runtime.get(task_id).step("a").attempts == 2  # interrupted attempt + retry


def test_repeated_resume_does_not_re_execute(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)
    dispatcher.run_until_blocked(task_id)
    assert transport.capabilities == ["shell"]
    runs_before = len(runtime.store.list_runs(task_id=task_id))

    again = dispatcher.resume(task_id)

    assert again.status == "completed"
    assert again.steps_executed == 0
    assert again.runs == []
    assert transport.capabilities == ["shell"]
    assert len(runtime.store.list_runs(task_id=task_id)) == runs_before


def test_resume_after_crash_with_retry_budget(runtime: TaskRuntime) -> None:
    # A failed *run* left behind by a crash, not by an exhausted retry budget.
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell", max_retries=2)])
    runtime.begin_step(task_id, "s1", device_id=None)
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    result = dispatcher.resume(task_id)

    assert result.status == "completed"
    assert result.steps_executed == 1
    assert transport.capabilities == ["shell"]


def test_resume_unknown_task_raises(runtime: TaskRuntime) -> None:
    dispatcher = Dispatcher(runtime, FakeTransport())
    with pytest.raises(DispatchError):
        dispatcher.resume("task-does-not-exist")


def test_resume_refuses_a_fresh_task(runtime: TaskRuntime) -> None:
    task = runtime.create_task("agent.test", "fresh", [TaskStep(step_id="s1", capability="shell")])
    dispatcher = Dispatcher(runtime, FakeTransport())
    with pytest.raises(DispatchError):
        dispatcher.resume(task.task_id)


def test_recover_leaves_pending_step_with_same_attempt_count(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell", max_retries=1)])
    runtime.begin_step(task_id, "s1", device_id=None)

    recovered = runtime.recover(task_id)

    step = recovered.step("s1")
    assert step.status == "pending"
    assert step.run_id is None
    assert step.attempts == 1
    runs = runtime.store.list_runs(task_id=task_id)
    assert len(runs) == 1
    assert runs[0].status == "failed" and runs[0].error_ref == "interrupted"
