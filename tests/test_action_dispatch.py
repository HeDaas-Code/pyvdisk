"""Dispatch behaviour: one step, chains, retries, transport faults, events."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pytest

from pyvdisk.core.records import TaskStep
from pyvdisk.runtime.dispatch import (
    CapabilityResolver,
    DispatchError,
    DispatchResult,
    Dispatcher,
)
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime


# --- fakes -------------------------------------------------------------------


@dataclass
class FakeResponse:
    ok: bool = True
    status: str = "completed"
    output: Dict[str, Any] = field(default_factory=dict)
    artifacts: List[str] = field(default_factory=list)
    error: Optional[Dict[str, Any]] = None
    event_seq: int = 0


class FakeTransport:
    """Scripted transport: per-capability queue of ok/fail/raise outcomes."""

    def __init__(self, script: Optional[Dict[str, List[Any]]] = None) -> None:
        self.script = {key: list(value) for key, value in (script or {}).items()}
        self.calls: List[Any] = []

    def call(self, request: Any) -> FakeResponse:
        self.calls.append(request)
        queue = self.script.get(request.capability)
        outcome = queue.pop(0) if queue else "ok"
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(request)
        if outcome == "fail":
            return FakeResponse(
                ok=False, status="failed",
                error={"code": "E_STEP", "message": "capability refused"},
            )
        if outcome == "raise":
            raise RuntimeError("transport exploded")
        return FakeResponse(
            ok=True,
            status="completed",
            output={"capability": request.capability},
            artifacts=["artifact-" + request.step_id],
            event_seq=7,
        )

    @property
    def capabilities(self) -> List[str]:
        return [call.capability for call in self.calls]


@pytest.fixture()
def runtime() -> TaskRuntime:
    return TaskRuntime(InMemoryTaskStore())


def make_task(runtime: TaskRuntime, steps: List[TaskStep]) -> str:
    task = runtime.create_task("agent.test", "dispatch fixture", steps)
    runtime.plan(task.task_id)
    runtime.start(task.task_id)
    return task.task_id


# --- single step -------------------------------------------------------------


def test_single_step_success(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell", input={"cmd": "ls"})])
    transport = FakeTransport()
    events: List[Any] = []
    dispatcher = Dispatcher(runtime, transport, event_sink=lambda n, p: events.append((n, p)))

    result = dispatcher.dispatch_step(task_id, "s1")

    assert isinstance(result, DispatchResult)
    assert result.task_id == task_id
    assert result.status == "completed"
    assert result.steps_executed == 1
    assert result.last_error is None
    assert len(result.runs) == 1

    task = runtime.get(task_id)
    step = task.step("s1")
    assert task.status == "completed"
    assert step.status == "succeeded"
    assert step.output_ref == "artifact-s1"
    assert step.attempts == 1

    assert len(transport.calls) == 1
    request = transport.calls[0]
    assert request.capability == "shell"
    assert request.task_id == task_id
    assert request.step_id == "s1"
    assert request.run_id == result.runs[0]
    assert request.idempotency_key and request.step_id in request.idempotency_key
    assert request.input == {"cmd": "ls"}
    assert request.agent_id == "agent.test"

    run = runtime.store.get_run(result.runs[0])
    assert run is not None and run.status == "succeeded"
    assert run.result_ref == "artifact-s1"


def test_created_task_is_started_before_dispatch(runtime: TaskRuntime) -> None:
    task = runtime.create_task("agent.test", "auto start", [TaskStep(step_id="s1", capability="shell")])
    dispatcher = Dispatcher(runtime, FakeTransport())

    result = dispatcher.dispatch_step(task.task_id, "s1")

    assert result.status == "completed"
    assert runtime.get(task.task_id).status == "completed"


def test_dispatch_on_completed_task_is_noop(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)
    dispatcher.dispatch_step(task_id, "s1")

    again = dispatcher.dispatch_step(task_id, "s1")

    assert again.status == "completed"
    assert again.steps_executed == 0
    assert again.runs == []
    assert len(transport.calls) == 1


def test_unknown_step_raises(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])
    dispatcher = Dispatcher(runtime, FakeTransport())

    with pytest.raises(DispatchError):
        dispatcher.dispatch_step(task_id, "nope")


# --- chains ------------------------------------------------------------------


def test_multi_step_runs_in_dependency_order(runtime: TaskRuntime) -> None:
    steps = [
        TaskStep(step_id="a", capability="shell"),
        TaskStep(step_id="b", capability="http", depends_on=["a"]),
        TaskStep(step_id="c", capability="storage", depends_on=["b"]),
    ]
    task_id = make_task(runtime, steps)
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    result = dispatcher.run_until_blocked(task_id)

    assert result.status == "completed"
    assert result.steps_executed == 3
    assert result.last_error is None
    assert transport.capabilities == ["shell", "http", "storage"]
    task = runtime.get(task_id)
    assert [s.status for s in task.steps] == ["succeeded"] * 3
    assert len(result.runs) == 3


def test_run_until_blocked_stops_when_nothing_ready(runtime: TaskRuntime) -> None:
    # A step already in flight (crash before its result) is not "ready".
    task_id = make_task(runtime, [TaskStep(step_id="a", capability="shell")])
    runtime.begin_step(task_id, "a", device_id=None, idempotency_key="manual-crash")
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    result = dispatcher.run_until_blocked(task_id)

    assert result.status == "running"
    assert result.steps_executed == 0
    assert result.runs == []
    assert transport.calls == []
    assert runtime.get(task_id).step("a").status == "running"


# --- failures ----------------------------------------------------------------


def test_failed_step_retries_then_succeeds(runtime: TaskRuntime) -> None:
    steps = [TaskStep(step_id="s1", capability="flaky", max_retries=2)]
    task_id = make_task(runtime, steps)
    transport = FakeTransport({"flaky": ["fail", "ok"]})
    dispatcher = Dispatcher(runtime, transport)

    result = dispatcher.run_until_blocked(task_id)

    assert result.status == "completed"
    assert result.steps_executed == 2
    assert result.last_error == "E_STEP: capability refused"
    assert len(result.runs) == 2
    first, second = (runtime.store.get_run(run_id) for run_id in result.runs)
    assert first.status == "failed" and first.error_ref == "E_STEP: capability refused"
    assert second.status == "succeeded"
    assert runtime.get(task_id).step("s1").attempts == 2


def test_failed_step_exhausts_retries_and_fails_task(runtime: TaskRuntime) -> None:
    steps = [TaskStep(step_id="s1", capability="flaky", max_retries=1)]
    task_id = make_task(runtime, steps)
    transport = FakeTransport({"flaky": ["fail", "fail"]})
    events: List[str] = []
    dispatcher = Dispatcher(runtime, transport, event_sink=lambda n, p: events.append(n))

    result = dispatcher.run_until_blocked(task_id)

    assert result.status == "failed"
    assert result.steps_executed == 2
    assert runtime.get(task_id).step("s1").status == "failed"
    assert events == [
        "step.started", "step.failed",
        "step.started", "step.failed", "task.failed",
    ]


def test_transport_exception_is_swallowed_and_marks_failure(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell", max_retries=0)])
    transport = FakeTransport({"shell": ["raise"]})
    dispatcher = Dispatcher(runtime, transport)

    result = dispatcher.dispatch_step(task_id, "s1")  # must not raise

    assert result.status == "failed"
    assert result.steps_executed == 1
    assert result.last_error is not None
    assert "transport_error:RuntimeError" in result.last_error
    assert "transport exploded" in result.last_error
    run = runtime.store.get_run(result.runs[0])
    assert run is not None and run.status == "failed"
    assert run.error_ref is not None and run.error_ref.startswith("transport_error:RuntimeError")
    task = runtime.get(task_id)
    assert task.status == "failed"
    assert task.step("s1").status == "failed"


def test_transport_exception_keeps_task_running_when_retryable(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell", max_retries=2)])
    dispatcher = Dispatcher(runtime, FakeTransport({"shell": ["raise"]}))

    result = dispatcher.dispatch_step(task_id, "s1")

    assert result.status == "running"
    task = runtime.get(task_id)
    assert task.status == "running"
    assert task.step("s1").status == "pending"
    assert task.step("s1").attempts == 1


# --- events ------------------------------------------------------------------


def test_event_sink_order_and_payloads(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])
    transport = FakeTransport()
    events: List[Any] = []
    dispatcher = Dispatcher(runtime, transport, event_sink=lambda n, p: events.append((n, p)))

    dispatcher.dispatch_step(task_id, "s1")

    assert [name for name, _ in events] == ["step.started", "step.completed", "task.completed"]
    started = events[0][1]
    run_id = started["run_id"]
    assert started["task_id"] == task_id
    assert started["step_id"] == "s1"
    assert started["attempt"] == 1
    assert events[1][1]["output_ref"] == "artifact-s1"
    assert events[1][1]["event_seq"] == 7
    assert all(payload["run_id"] == run_id for _, payload in events)


def test_broken_event_sink_does_not_disturb_dispatch(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])

    def sink(name: str, payload: Dict[str, Any]) -> None:
        raise RuntimeError("sink is down")

    dispatcher = Dispatcher(runtime, FakeTransport(), event_sink=sink)
    result = dispatcher.dispatch_step(task_id, "s1")

    assert result.status == "completed"


# --- device resolution -------------------------------------------------------


def test_resolver_picks_device_by_capability(runtime: TaskRuntime) -> None:
    steps = [
        TaskStep(step_id="a", capability="http"),
        TaskStep(step_id="b", capability="shell", target_device="dev-pinned"),
        TaskStep(step_id="c", capability="unknown"),
    ]
    task_id = make_task(runtime, steps)
    resolver = CapabilityResolver(default_device="dev-default")
    resolver.register("http", "dev-http")
    resolver.register("shell", "dev-shell")
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport, resolver=resolver)

    dispatcher.run_until_blocked(task_id)

    devices = {run.step_id: run.device_id for run in runtime.store.list_runs(task_id=task_id)}
    assert devices == {"a": "dev-http", "b": "dev-pinned", "c": "dev-default"}
    request_devices = {call.step_id: call.device_id for call in transport.calls}
    assert request_devices == {"a": "dev-http", "b": "dev-pinned", "c": "dev-default"}


def test_resolver_without_default_returns_none(runtime: TaskRuntime) -> None:
    resolver = CapabilityResolver()
    assert resolver.resolve(TaskStep(step_id="s1", capability="http")) is None
    resolver.register("http", "dev-http")
    assert resolver.resolve(TaskStep(step_id="s1", capability="http")) == "dev-http"

    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])
    dispatcher = Dispatcher(runtime, FakeTransport(), resolver=resolver)
    result = dispatcher.dispatch_step(task_id, "s1")
    run = runtime.store.get_run(result.runs[0])
    assert run is not None and run.device_id is None


# --- budget ------------------------------------------------------------------


def test_max_steps_guard_raises(runtime: TaskRuntime) -> None:
    steps = [TaskStep(step_id="s{0}".format(i), capability="shell") for i in range(5)]
    task_id = make_task(runtime, steps)
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    with pytest.raises(DispatchError) as excinfo:
        dispatcher.run_until_blocked(task_id, max_steps=2)

    assert "max_steps=2" in str(excinfo.value)
    assert len(transport.calls) == 2
    assert runtime.get(task_id).status == "running"


def test_max_steps_zero_raises_before_any_call(runtime: TaskRuntime) -> None:
    task_id = make_task(runtime, [TaskStep(step_id="s1", capability="shell")])
    transport = FakeTransport()
    dispatcher = Dispatcher(runtime, transport)

    with pytest.raises(DispatchError):
        dispatcher.run_until_blocked(task_id, max_steps=0)
    assert transport.calls == []
