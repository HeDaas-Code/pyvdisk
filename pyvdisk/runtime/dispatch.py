"""Action dispatch: turn ready task steps into wire calls and settled runs.

:class:`Dispatcher` is the only place where a task graph meets the wire. It asks
:class:`~pyvdisk.runtime.tasks.TaskRuntime` for ready steps, turns each one into
a request envelope, hands that to a transport, and reports the outcome back to
the runtime through the public task API only -- it never writes a
``TaskRecord`` itself.

Events (``event_sink(name, payload)``) emitted from here::

    step.started    step.completed    step.failed
    task.completed  task.failed       task.cancelled

Every payload carries ``task_id``/``step_id``/``run_id`` plus run-specific
detail (``attempt``, ``device_id``, ``output_ref``, ``error``, ``retryable``,
``event_seq``). A broken sink never disturbs dispatch.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from ..core.records import TASK_TERMINAL, RunAttempt, TaskRecord, TaskStep, new_id

try:  # the envelope family ships with the core; keep a minimal fallback anyway
    from ..protocol.envelopes import make_request as _make_request
except Exception:  # pragma: no cover - only on a partial checkout
    _make_request = None


__all__ = [
    "DispatchError",
    "DispatchResult",
    "Transport",
    "CapabilityResolver",
    "Dispatcher",
    "EVENT_STEP_STARTED",
    "EVENT_STEP_COMPLETED",
    "EVENT_STEP_FAILED",
    "EVENT_TASK_COMPLETED",
    "EVENT_TASK_FAILED",
    "EVENT_TASK_CANCELLED",
]

EVENT_STEP_STARTED = "step.started"
EVENT_STEP_COMPLETED = "step.completed"
EVENT_STEP_FAILED = "step.failed"
EVENT_TASK_COMPLETED = "task.completed"
EVENT_TASK_FAILED = "task.failed"
EVENT_TASK_CANCELLED = "task.cancelled"

#: Public statuses a :class:`DispatchResult` may carry.
RESULT_STATUSES = ("completed", "running", "failed", "blocked", "cancelled")

_SUCCESS_STATUSES = frozenset(("completed", "succeeded", "ok", "success", "done"))
_FAILURE_STATUSES = frozenset(("failed", "failure", "error", "rejected", "cancelled", "timeout"))

#: Task states dispatch may lift into ``running`` before starting a step.
_STARTABLE = ("created", "planned", "waiting")

#: Task states that pass through ``recovering`` on the way back to ``running``.
_RECOVERABLE = ("running", "failed", "recovering")


class DispatchError(RuntimeError):
    """Dispatch cannot proceed: bad ids, illegal lifecycle, or step budget."""


@dataclass
class DispatchResult:
    """What one dispatch call achieved, expressed in task-level terms."""

    task_id: str
    status: str
    steps_executed: int = 0
    last_error: Optional[str] = None
    runs: List[str] = field(default_factory=list)


@runtime_checkable
class Transport(Protocol):
    """The wire: one request in, one response out.

    A response exposes ``ok``/``status``/``output``/``artifacts``/``error``/
    ``event_seq``; both attribute access and mapping access are accepted.
    """

    def call(self, request: Any) -> Any:
        ...


class CapabilityResolver:
    """Pick a target device for a step, by capability name or fallback.

    ``step.target_device`` always wins; the resolver is consulted only for steps
    that do not pin a device themselves. ``default_device`` is returned when no
    capability mapping matches.
    """

    def __init__(self, default_device: Optional[str] = None) -> None:
        self.default_device = default_device
        self._routes: Dict[str, str] = {}

    def register(self, capability: str, device_id: str) -> None:
        """Route ``capability`` to ``device_id`` (last registration wins)."""
        if not isinstance(capability, str) or not capability.strip():
            raise DispatchError("capability must be a non-empty string")
        if not isinstance(device_id, str) or not device_id.strip():
            raise DispatchError("device_id must be a non-empty string")
        self._routes[capability.strip()] = device_id.strip()

    def unregister(self, capability: str) -> None:
        self._routes.pop(capability, None)

    def resolve(self, step: TaskStep) -> Optional[str]:
        """Return the device for ``step``'s capability, else the default."""
        capability = getattr(step, "capability", None)
        if isinstance(capability, str) and capability in self._routes:
            return self._routes[capability]
        return self.default_device

    def routes(self) -> Dict[str, str]:
        return dict(self._routes)


# --- response adapters -------------------------------------------------------


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _response_ok(response: Any) -> bool:
    ok = _field(response, "ok", None)
    if isinstance(ok, bool):
        return ok
    status = _field(response, "status", None)
    if isinstance(status, str):
        return status.strip().lower() in _SUCCESS_STATUSES
    return False


def _response_error(response: Any) -> str:
    error = _field(response, "error", None)
    if error is not None:
        if isinstance(error, str):
            return error or "transport_error"
        code = _field(error, "code", None)
        message = _field(error, "message", None)
        detail = ": ".join(str(part) for part in (code, message) if part)
        if detail:
            return detail
        return repr(error)
    status = _field(response, "status", None)
    if isinstance(status, str) and status.strip():
        return "transport_status:{0}".format(status.strip().lower())
    return "transport_error:unknown"


def _response_output_ref(response: Any) -> Optional[str]:
    artifacts = _field(response, "artifacts", None)
    if isinstance(artifacts, (list, tuple)):
        for item in artifacts:
            if isinstance(item, str) and item.strip():
                return item
    output = _field(response, "output", None)
    if isinstance(output, dict):
        ref = output.get("output_ref") or output.get("result_ref")
        if isinstance(ref, str) and ref.strip():
            return ref
    return None


def _fallback_request(task: TaskRecord, step: TaskStep, run: RunAttempt,
                      device_id: Optional[str], idempotency_key: Optional[str]) -> Any:
    """Minimal stand-in used only when :mod:`pyvdisk.protocol.envelopes` is absent."""

    @dataclass
    class _Request:
        request_id: str
        capability: str
        agent_id: str
        device_id: Optional[str]
        task_id: str
        step_id: str
        run_id: str
        input: Dict[str, Any]
        idempotency_key: Optional[str]
        context_version: int = 0
        deadline_ns: Optional[int] = None

        def to_dict(self) -> Dict[str, Any]:
            return {
                "request_id": self.request_id,
                "capability": self.capability,
                "agent_id": self.agent_id,
                "device_id": self.device_id,
                "task_id": self.task_id,
                "step_id": self.step_id,
                "run_id": self.run_id,
                "input": dict(self.input),
                "idempotency_key": self.idempotency_key,
                "context_version": self.context_version,
                "deadline_ns": self.deadline_ns,
            }

    deadline_ns = None
    if isinstance(step.timeout_ms, int) and step.timeout_ms > 0:
        deadline_ns = time.time_ns() + step.timeout_ms * 1_000_000
    return _Request(
        request_id=run.request_id or new_id("req"),
        capability=step.capability,
        agent_id=task.agent_id,
        device_id=device_id,
        task_id=task.task_id,
        step_id=step.step_id,
        run_id=run.run_id,
        input=dict(step.input or {}),
        idempotency_key=idempotency_key,
        context_version=task.version,
        deadline_ns=deadline_ns,
    )


def _public_status(status: str) -> str:
    """Map a task lifecycle state onto the five dispatch statuses."""
    if status in RESULT_STATUSES:
        return status
    if status == "recovering":
        return "running"
    return "blocked"


class Dispatcher:
    """Drive a :class:`TaskRuntime` task graph over a :class:`Transport`."""

    def __init__(
        self,
        runtime: Any,
        transport: Transport,
        resolver: Optional[CapabilityResolver] = None,
        event_sink: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> None:
        if runtime is None:
            raise DispatchError("runtime is required")
        if transport is None:
            raise DispatchError("transport is required")
        if not callable(getattr(transport, "call", None)):
            raise DispatchError("transport must expose call(request)")
        self.runtime = runtime
        self.transport = transport
        self.resolver = resolver
        self.event_sink = event_sink

    # -- event plumbing ------------------------------------------------------
    def _emit(self, name: str, task_id: str, step_id: Optional[str],
              run_id: Optional[str], **extra: Any) -> None:
        sink = self.event_sink
        if sink is None:
            return
        payload: Dict[str, Any] = {"task_id": task_id, "step_id": step_id, "run_id": run_id}
        payload.update(extra)
        try:
            sink(name, payload)
        except Exception:  # a broken sink must never break dispatch
            pass

    # -- runtime adapters ----------------------------------------------------
    def _task(self, task_id: str) -> TaskRecord:
        try:
            return self.runtime.get(task_id)
        except Exception as exc:
            raise DispatchError("cannot load task {0!r}: {1}".format(task_id, exc)) from exc

    def _step(self, task: TaskRecord, step_id: str) -> TaskStep:
        for step in task.steps:
            if step.step_id == step_id:
                return step
        raise DispatchError(
            "unknown step {0!r} in task {1!r}".format(step_id, task.task_id))

    def _ready_steps(self, task_id: str) -> List[TaskStep]:
        try:
            return list(self.runtime.ready_steps(task_id))
        except Exception as exc:
            raise DispatchError(
                "cannot list ready steps of {0!r}: {1}".format(task_id, exc)) from exc

    def _call_runtime(self, method: str, *args: Any, **kwargs: Any) -> Any:
        func = getattr(self.runtime, method, None)
        if func is None:
            raise DispatchError(
                "runtime does not implement {0}(); cannot dispatch".format(method))
        try:
            return func(*args, **kwargs)
        except DispatchError:
            raise
        except Exception as exc:
            raise DispatchError(
                "runtime.{0} failed for {1!r}: {2}".format(method, args[0] if args else "", exc)
            ) from exc

    def _ensure_running(self, task: TaskRecord) -> TaskRecord:
        if task.status == "running" or task.status in TASK_TERMINAL:
            return task
        if task.status in _STARTABLE:
            if task.status == "created":
                task = self._call_runtime("plan", task.task_id)
            task = self._call_runtime("start", task.task_id)
            return task
        raise DispatchError(
            "task {0!r} is {1}; call resume() to bring it back".format(task.task_id, task.status))

    def _resolve_device(self, step: TaskStep) -> Optional[str]:
        if step.target_device:
            return step.target_device
        if self.resolver is None:
            return None
        try:
            device = self.resolver.resolve(step)
        except Exception as exc:
            raise DispatchError(
                "resolver failed for step {0!r}: {1}".format(step.step_id, exc)) from exc
        return device if device else None

    @staticmethod
    def _idempotency_key(task_id: str, step_id: str, attempt: int) -> str:
        return "{0}:{1}:{2}".format(task_id, step_id, attempt + 1)

    def _build_request(self, task: TaskRecord, step: TaskStep, run: RunAttempt,
                       device_id: Optional[str], idempotency_key: str) -> Any:
        if _make_request is None:
            return _fallback_request(task, step, run, device_id, idempotency_key)
        deadline_ns = None
        if isinstance(step.timeout_ms, int) and step.timeout_ms > 0:
            deadline_ns = time.time_ns() + step.timeout_ms * 1_000_000
        try:
            return _make_request(
                step.capability,
                task.agent_id,
                dict(step.input or {}),
                request_id=run.request_id,
                device_id=device_id,
                task_id=task.task_id,
                step_id=step.step_id,
                run_id=run.run_id,
                context_version=task.version,
                deadline_ns=deadline_ns,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise DispatchError(
                "cannot build request for step {0!r}: {1}".format(step.step_id, exc)) from exc

    # -- dispatch ------------------------------------------------------------
    def dispatch_step(self, task_id: str, step_id: str) -> DispatchResult:
        """Run exactly one attempt of one ready step."""
        task = self._task(task_id)
        if task.status in TASK_TERMINAL:
            return DispatchResult(task_id, _public_status(task.status), 0, None, [])
        task = self._ensure_running(task)
        if task.status in TASK_TERMINAL:
            return DispatchResult(task_id, _public_status(task.status), 0, None, [])

        step = self._step(task, step_id)
        if step.status in ("succeeded", "skipped"):
            return DispatchResult(task_id, _public_status(task.status), 0, None, [])

        device_id = self._resolve_device(step)
        idempotency_key = self._idempotency_key(task_id, step_id, step.attempts)
        run = self._call_runtime(
            "begin_step", task_id, step_id,
            device_id=device_id, idempotency_key=idempotency_key,
        )
        if not isinstance(run, RunAttempt):
            raise DispatchError(
                "begin_step returned {0!r}, expected RunAttempt".format(type(run).__name__))

        # A replayed idempotency key returns the settled run: never call twice.
        if getattr(run, "status", None) != "running":
            return DispatchResult(task_id, _public_status(task.status), 0, None, [])

        self._emit(
            EVENT_STEP_STARTED, task_id, step_id, run.run_id,
            attempt=run.attempt, device_id=run.device_id,
            capability=step.capability, idempotency_key=idempotency_key,
        )

        try:
            request = self._build_request(task, step, run, device_id, idempotency_key)
        except DispatchError as exc:
            error = "request_error:{0}".format(exc)
            task = self._fail(task_id, step_id, error)
            self._emit_failure(task, step_id, run.run_id, error, retryable=False)
            return DispatchResult(task_id, _public_status(task.status), 1, error, [run.run_id])

        try:
            response = self.transport.call(request)
        except Exception as exc:
            error = "transport_error:{0}: {1}".format(type(exc).__name__, exc)
            task = self._fail(task_id, step_id, error)
            self._emit_failure(
                task, step_id, run.run_id, error,
                exception=type(exc).__name__, retryable=task.status == "running",
            )
            return DispatchResult(task_id, _public_status(task.status), 1, error, [run.run_id])

        event_seq = _field(response, "event_seq", None)
        if _response_ok(response):
            output_ref = _response_output_ref(response)
            task = self._call_runtime("complete_step", task_id, step_id, output_ref=output_ref)
            self._emit(
                EVENT_STEP_COMPLETED, task_id, step_id, run.run_id,
                output_ref=output_ref, event_seq=event_seq, attempt=run.attempt,
            )
            if task.status == "completed":
                self._emit(EVENT_TASK_COMPLETED, task_id, step_id, run.run_id,
                           event_seq=event_seq)
            return DispatchResult(task_id, _public_status(task.status), 1, None, [run.run_id])

        error = _response_error(response)
        task = self._call_runtime(
            "fail_step", task_id, step_id, error_ref=error, retry=True)
        self._emit_failure(
            task, step_id, run.run_id, error,
            event_seq=event_seq, retryable=task.status == "running",
        )
        return DispatchResult(task_id, _public_status(task.status), 1, error, [run.run_id])

    def _fail(self, task_id: str, step_id: str, error: str) -> TaskRecord:
        return self._call_runtime(
            "fail_step", task_id, step_id, error_ref=error, retry=True)

    def _emit_failure(self, task: TaskRecord, step_id: str, run_id: str,
                      error: str, **extra: Any) -> None:
        self._emit(EVENT_STEP_FAILED, task.task_id, step_id, run_id, error=error, **extra)
        if task.status == "failed":
            self._emit(EVENT_TASK_FAILED, task.task_id, step_id, run_id, error=error)

    # -- whole-task driving ---------------------------------------------------
    def run_until_blocked(self, task_id: str, max_steps: int = 100) -> DispatchResult:
        """Dispatch ready steps until the task settles or nothing is ready."""
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 0:
            raise DispatchError("max_steps must be an int >= 0, got {0!r}".format(max_steps))

        executed = 0
        runs: List[str] = []
        last_error: Optional[str] = None

        while True:
            task = self._task(task_id)
            if task.status in TASK_TERMINAL:
                break
            ready = self._ready_steps(task_id)
            if not ready:
                break
            if executed >= max_steps:
                raise DispatchError(
                    "task {0!r} exceeded max_steps={1}".format(task_id, max_steps))
            result = self.dispatch_step(task_id, ready[0].step_id)
            executed += result.steps_executed
            runs.extend(result.runs)
            if result.last_error is not None:
                last_error = result.last_error
            if result.steps_executed == 0:
                break

        task = self._task(task_id)
        return DispatchResult(
            task_id=task_id,
            status=_public_status(task.status),
            steps_executed=executed,
            last_error=last_error,
            runs=runs,
        )

    def resume(self, task_id: str, max_steps: int = 100) -> DispatchResult:
        """Recover interrupted runs, then continue the task."""
        task = self._task(task_id)
        if task.status in TASK_TERMINAL:
            return DispatchResult(task_id, _public_status(task.status), 0, None, [])
        if task.status not in _RECOVERABLE:
            raise DispatchError(
                "task {0!r} is {1}; resume needs running|failed|recovering".format(
                    task_id, task.status))
        self._call_runtime("recover", task_id)
        return self.run_until_blocked(task_id, max_steps=max_steps)

    def cancel(self, task_id: str) -> DispatchResult:
        """Cancel the task through the runtime and report the settled status."""
        task = self._task(task_id)
        if task.status == "cancelled":
            return DispatchResult(task_id, "cancelled", 0, None, [])
        if task.status in TASK_TERMINAL:
            raise DispatchError(
                "task {0!r} is already {1}".format(task_id, task.status))
        task = self._call_runtime("cancel", task_id)
        self._emit(EVENT_TASK_CANCELLED, task_id, None, None)
        return DispatchResult(task_id, _public_status(task.status), 0, None, [])
