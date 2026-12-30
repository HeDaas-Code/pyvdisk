"""Stable, embeddable entry point for the agent core (product name: Loom).

The agent core is a **library**, not a daemon.  A host Python application opens
one :class:`AgentCore`, uses the service facades, and closes it.  Nothing here
starts a listener, a scheduler thread or a subprocess.

    from pyvdisk.agent import AgentCore, AgentCoreConfig

    with AgentCore.open("/tmp/echo.vdisk",
                        config=AgentCoreConfig(display_name="Echo")) as core:
        core.devices.register("device.desktop.main", capabilities=["file.read"],
                              activate=True)
        task = core.tasks.create("read the report",
                                 [{"step_id": "read", "capability": "file.read",
                                   "target_device": "device.desktop.main"}])

Ownership rules
---------------
* ``AgentCore.open(path)`` opens (and on ``auto_create`` creates) the image and
  owns it: ``close()`` closes it.
* ``AgentCore.open(disk=existing)`` borrows a mounted ``DataDisk``; ``close()``
  never closes it.
* Every subsystem shares the single ``CheckpointStore`` of that image, so the
  in-memory projection stays consistent inside one process.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .core.capability import CapabilityRegistry
from .core.events import EventBus, EventIngestResult, SequenceViolation
from .core.policy import PolicyEngine
from .core.records import (
    AgentIdentity,
    DeviceRecord,
    IntentState,
    MemoryRecord,
    PersonaState,
    RunAttempt,
    TaskRecord,
    TaskStep,
)
from .core.state import CoreState
from .device.registry import DeviceRegistry
from .memory.context import CompiledContext, ContextCompiler
from .memory.store import MemoryStore, ProposalResult
from .protocol.envelopes import EventEnvelope
from .protocol.topics import topic_for
from .runtime.dispatch import CapabilityResolver, Dispatcher, DispatchResult
from .runtime.tasks import TaskRuntime

__all__ = [
    "AgentCoreError",
    "AgentCoreConfig",
    "AgentCore",
    "DeviceService",
    "TaskService",
    "MemoryService",
    "EventService",
    "EventSubscription",
    "ContextService",
]

DEFAULT_SIZE_BYTES = 64 * 1024 * 1024


class AgentCoreError(RuntimeError):
    """Raised when the core cannot be opened, used or closed as requested."""


@dataclass(frozen=True)
class AgentCoreConfig:
    """Everything a host application needs to configure one core instance."""

    agent_id: str = ""
    display_name: str = "Agent"
    continuity_id: str = ""
    auto_create: bool = True
    size_bytes: int = DEFAULT_SIZE_BYTES
    memory_policy: str = "newest_wins"
    default_device: Optional[str] = None
    persona_style: str = "direct"
    language: str = "zh-CN"

    def validate(self) -> "AgentCoreConfig":
        if not isinstance(self.size_bytes, int) or isinstance(self.size_bytes, bool):
            raise AgentCoreError("size_bytes must be an int")
        if self.size_bytes <= 0:
            raise AgentCoreError("size_bytes must be > 0")
        if not isinstance(self.display_name, str) or not self.display_name.strip():
            raise AgentCoreError("display_name must be non-empty")
        return self


# --- services ----------------------------------------------------------------


class DeviceService:
    """Device bodies of this one agent: registration, lifecycle, lookup."""

    def __init__(self, state: CoreState, registry: DeviceRegistry) -> None:
        self._state = state
        self._registry = registry

    def register(self, device_id: str, *, device_type: str = "generic",
                 capabilities: Optional[Iterable[str]] = None,
                 platform: str = "", activate: bool = False,
                 metadata: Optional[Dict[str, Any]] = None) -> DeviceRecord:
        identity = self._require_identity()
        record = DeviceRecord(
            device_id=device_id,
            agent_id=identity.agent_id,
            device_type=device_type,
            platform=platform,
            lifecycle="inactive",
            capabilities=sorted({c for c in (capabilities or []) if c}),
            metadata=dict(metadata or {}),
        )
        self._registry.register(record)
        self._state.save_device(self._registry.get(device_id))
        if activate:
            return self.activate(device_id)
        return self.get(device_id)

    def _require_identity(self) -> AgentIdentity:
        identity = self._state.load_identity()
        if identity is None:
            raise AgentCoreError("core has no identity; open the core first")
        return identity

    def get(self, device_id: str) -> DeviceRecord:
        record = self._registry.get(device_id)
        if record is None:
            raise AgentCoreError("unknown device: {0}".format(device_id))
        return record

    def list(self, lifecycle: Optional[str] = None) -> List[DeviceRecord]:
        identity = self._state.load_identity()
        agent_id = identity.agent_id if identity is not None else None
        return self._registry.list(agent_id=agent_id, lifecycle=lifecycle)

    def activate(self, device_id: str) -> DeviceRecord:
        return self._persist(self._registry.activate(device_id))

    def deactivate(self, device_id: str) -> DeviceRecord:
        return self._persist(self._registry.deactivate(device_id))

    def degrade(self, device_id: str) -> DeviceRecord:
        return self._persist(self._registry.degrade(device_id))

    def recover(self, device_id: str) -> DeviceRecord:
        return self._persist(self._registry.recover(device_id))

    def heartbeat(self, device_id: str, now_ns: Optional[int] = None) -> DeviceRecord:
        return self._persist(self._registry.heartbeat(device_id, now_ns))

    def set_capabilities(self, device_id: str, capabilities: Iterable[str]) -> DeviceRecord:
        """Refresh discovery without changing the device lifecycle."""
        if isinstance(capabilities, str):
            raise ValueError("capabilities must be a collection of names")
        return self._persist(self._registry.set_capabilities(device_id, list(capabilities)))

    def find_capability(self, capability: str,
                        lifecycle: Optional[str] = "active") -> List[DeviceRecord]:
        identity = self._state.load_identity()
        agent_id = identity.agent_id if identity is not None else None
        found = self._registry.find_capability(capability, lifecycle=lifecycle)
        return [r for r in found if agent_id is None or r.agent_id == agent_id]

    def _persist(self, record: DeviceRecord) -> DeviceRecord:
        self._state.save_device(record)
        return record


class TaskService:
    """Task graph facade: create, run, recover, inspect."""

    def __init__(self, state: CoreState, runtime: TaskRuntime,
                 resolver: CapabilityResolver, events: "EventService",
                 transport_provider: Optional[Any] = None) -> None:
        self._state = state
        self._runtime = runtime
        self._resolver = resolver
        self._events = events
        self._transport_provider = transport_provider

    def _resolve_transport(self, transport: Any) -> Any:
        if transport is not None:
            return transport
        provider = self._transport_provider
        if callable(provider):
            return provider()
        return provider

    def create(self, goal: str, steps: Sequence[Any], *, priority: int = 50,
               task_id: Optional[str] = None, checkpoint: Optional[str] = None) -> TaskRecord:
        identity = self._state.load_identity()
        if identity is None:
            raise AgentCoreError("core has no identity; open the core first")
        coerced = [s if isinstance(s, TaskStep) else TaskStep(**s) for s in steps]
        return self._runtime.create_task(identity.agent_id, goal, coerced,
                                         priority=priority, task_id=task_id, checkpoint=checkpoint)

    def save_checkpoint(self, task_id: str, checkpoint: str, *, expected_version: int,
                        status: Optional[str] = None,
                        append_steps: Sequence[Any] = ()) -> TaskRecord:
        """Save application state with a validated task transition or graph extension."""
        return self._runtime.save_checkpoint(
            task_id, checkpoint, expected_version=expected_version, status=status,
            append_steps=[s if isinstance(s, TaskStep) else TaskStep(**s) for s in append_steps])

    def get(self, task_id: str) -> TaskRecord:
        return self._runtime.get(task_id)

    def list(self, status: Optional[str] = None) -> List[TaskRecord]:
        return self._state.list_tasks(status)

    def plan(self, task_id: str) -> TaskRecord:
        return self._runtime.plan(task_id)

    def start(self, task_id: str) -> TaskRecord:
        return self._runtime.start(task_id)

    def ready_steps(self, task_id: str) -> List[TaskStep]:
        return self._runtime.ready_steps(task_id)

    def begin_step(self, task_id: str, step_id: str, *,
                   idempotency_key: Optional[str] = None) -> RunAttempt:
        task = self._runtime.get(task_id)
        device = None
        for step in task.steps:
            if step.step_id == step_id:
                device = step.target_device or self._resolver.resolve(step)
                break
        return self._runtime.begin_step(task_id, step_id, device_id=device,
                                        idempotency_key=idempotency_key)

    def complete_step(self, task_id: str, step_id: str,
                      output_ref: Optional[str] = None, *, auto_complete: bool = True,
                      checkpoint: Optional[str] = None) -> TaskRecord:
        return self._runtime.complete_step(task_id, step_id, output_ref=output_ref,
                                           auto_complete=auto_complete, checkpoint=checkpoint)

    def fail_step(self, task_id: str, step_id: str, error_ref: Optional[str] = None,
                  retry: bool = True, *, checkpoint: Optional[str] = None) -> TaskRecord:
        return self._runtime.fail_step(task_id, step_id, error_ref=error_ref,
                                       retry=retry, checkpoint=checkpoint)

    def cancel(self, task_id: str) -> TaskRecord:
        return self._runtime.cancel(task_id)

    def recover(self, task_id: str) -> TaskRecord:
        return self._runtime.recover(task_id)

    def snapshot(self, task_id: str) -> Dict[str, Any]:
        return self._runtime.snapshot(task_id)

    def run(self, task_id: str, transport: Any = None) -> DispatchResult:
        """Drive the task graph until it blocks or finishes.

        ``transport`` is anything exposing ``call(request)``; without one this is
        a local-only facade error rather than a silent no-op.
        """
        transport = self._resolve_transport(transport)
        if transport is None:
            raise AgentCoreError(
                "tasks.run needs a transport exposing call(request); "
                "pass transport=..., open the core with transport=..., "
                "or use begin_step/complete_step directly")
        return self._dispatcher(transport).run_until_blocked(task_id)

    def _dispatcher(self, transport: Any) -> Dispatcher:
        def sink(name: str, payload: Dict[str, Any]) -> None:
            self._events.append(
                topic_for("task_progress"), name, payload,
                source_node=payload.get("device_id") or "agent.core",
                task_id=payload.get("task_id"),
                step_id=payload.get("step_id"),
            )
        return Dispatcher(self._runtime, transport, resolver=self._resolver,
                                event_sink=sink)

    def resume(self, task_id: str, transport: Any = None) -> DispatchResult:
        transport = self._resolve_transport(transport)
        if transport is None:
            raise AgentCoreError("tasks.resume needs a transport exposing call(request)")
        return self._dispatcher(transport).resume(task_id)


class MemoryService:
    """Structured memory: propose, commit, supersede, recall."""

    def __init__(self, state: CoreState, store: MemoryStore) -> None:
        self._state = state
        self._store = store

    def remember(self, subject: str, predicate: str, object_: str, content: str = "",
                 *, type_: str = "semantic", source_event: str = "",
                 source_device: str = "", confidence: float = 1.0,
                 memory_id: Optional[str] = None) -> MemoryRecord:
        identity = self._state.load_identity()
        if identity is None:
            raise AgentCoreError("core has no identity; open the core first")
        record = MemoryRecord(
            agent_id=identity.agent_id,
            type=type_,
            subject=subject,
            predicate=predicate,
            object=object_,
            content=content or "{0} {1} {2}".format(subject, predicate, object_),
            source_event=source_event,
            source_device=source_device,
            confidence=confidence,
        )
        if memory_id:
            record.memory_id = memory_id
        return self._store.commit(record)

    def propose(self, record: MemoryRecord) -> ProposalResult:
        return self._store.propose(record)

    def supersede(self, old_id: str, new_record: MemoryRecord) -> MemoryRecord:
        return self._store.supersede(old_id, new_record)

    def expire(self, memory_id: str) -> MemoryRecord:
        """Close one active memory while retaining its historical record."""
        identity = self._state.load_identity()
        if identity is None:
            raise AgentCoreError("core has no identity; open the core first")
        record = self._store.get(memory_id)
        if record is None or record.agent_id != identity.agent_id:
            raise AgentCoreError("unknown memory: {0}".format(memory_id))
        return self._store.expire(memory_id)

    def recall(self, query: str = "", *, limit: int = 10,
               type_: Optional[str] = None) -> List[MemoryRecord]:
        identity = self._state.load_identity()
        agent_id = identity.agent_id if identity is not None else ""
        return self._store.recall(agent_id, query=query, limit=limit, type_=type_)

    def list(self, *, active_only: bool = True,
             type_: Optional[str] = None) -> List[MemoryRecord]:
        identity = self._state.load_identity()
        agent_id = identity.agent_id if identity is not None else None
        return self._store.list(agent_id=agent_id, type_=type_, active_only=active_only)

    def get(self, memory_id: str) -> Optional[MemoryRecord]:
        return self._store.get(memory_id)


class EventSubscription:
    """One independent pull cursor. The host controls scheduling and checkpointing."""

    def __init__(self, events: "EventService", topic: str, after_seq: int) -> None:
        if not isinstance(topic, str) or not topic.strip():
            raise ValueError("a subscription needs a topic")
        if type(after_seq) is not int or after_seq < 0:
            raise ValueError("after_seq must be a non-negative integer")
        self._events = events
        self.topic = topic
        self.cursor = after_seq

    def poll(self, limit: int = 100) -> List[EventEnvelope]:
        """Read the next contiguous batch. Never silently skip an expired cursor."""
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit must be a positive integer")
        rows = self._events.read(self.topic, after_seq=self.cursor, limit=limit)
        if (any(e.sequence != self.cursor + i for i, e in enumerate(rows, 1))
                or (not rows and self._events.last_seq(self.topic) > self.cursor)):
            raise SequenceViolation("event gap on {0!r} after {1}".format(self.topic, self.cursor))
        if rows:
            self.cursor = rows[-1].sequence
        return rows


class EventService:
    """Append-only agent event stream."""

    def __init__(self, state: CoreState, bus: EventBus,
                 closed_check: Optional[Any] = None) -> None:
        self._state = state
        self._bus = bus
        self._closed_check = closed_check

    def _ensure_open(self) -> None:
        check = self._closed_check
        if callable(check) and check():
            raise AgentCoreError("core is closed")

    def append(self, topic: str, type: str, payload: Optional[Dict[str, Any]] = None,
               *, source_node: str = "agent.core", **ids) -> EventEnvelope:
        self._ensure_open()
        identity = self._state.load_identity()
        agent_id = ids.pop("agent_id", None) or (
            identity.agent_id if identity is not None else "agent.core")
        return self._bus.append(topic, type, source_node, agent_id, payload, **ids)

    def ingest(self, event: EventEnvelope, *, device_id: str) -> EventIngestResult:
        """Durably ingest a device event and advance its source cursor."""
        self._ensure_open()
        if not isinstance(event, EventEnvelope):
            raise AgentCoreError("event must be an EventEnvelope")
        identity = self._state.load_identity()
        if identity is not None and event.agent_id != identity.agent_id:
            raise AgentCoreError("event agent_id does not match Core")
        return self._bus.ingest(event, device_id)

    def read(self, topic: Optional[str] = None, *, after_seq: int = 0,
             limit: int = 100) -> List[EventEnvelope]:
        self._ensure_open()
        return self._bus.read(topic, after_seq=after_seq, limit=limit)

    def subscribe(self, topic: str, *, after_seq: int = 0) -> EventSubscription:
        """Subscribe to a specific topic without starting a thread or listener."""
        self._ensure_open()
        return EventSubscription(self, topic, after_seq)

    def topics(self) -> List[str]:
        self._ensure_open()
        return self._bus.topics()

    def last_seq(self, topic: Optional[str] = None) -> int:
        self._ensure_open()
        return self._bus.last_seq(topic)

    def verify(self, topic: Optional[str] = None) -> bool:
        self._ensure_open()
        return self._bus.verify(topic)

    def count(self, topic: Optional[str] = None) -> int:
        self._ensure_open()
        return self._bus.count(topic)


class ContextService:
    """Compile the prompt-facing context for one device/task."""

    def __init__(self, state: CoreState, compiler: ContextCompiler) -> None:
        self._state = state
        self._compiler = compiler

    def compile(self, *, device_id: Optional[str] = None,
                task_id: Optional[str] = None, query: str = "",
                memory_limit: int = 8, event_limit: int = 5) -> CompiledContext:
        identity = self._state.load_identity()
        if identity is None:
            raise AgentCoreError("core has no identity; open the core first")
        return self._compiler.compile(identity.agent_id, device_id=device_id,
                                      task_id=task_id, query=query,
                                      memory_limit=memory_limit,
                                      event_limit=event_limit)


# --- the core ----------------------------------------------------------------


class AgentCore:
    """One agent, one authoritative state container, many optional bodies."""

    # Declared on the class so introspection tools can discover the stable
    # service surface before an instance is opened.  __init__ replaces these
    # placeholders with the concrete per-core facades.
    devices = None
    tasks = None
    memory = None
    events = None
    context = None

    def __init__(self, disk, config: AgentCoreConfig, *, owns_disk: bool,
                 state: CoreState, backend: Any = None) -> None:
        self.disk = disk
        self.config = config
        self._owns_disk = owns_disk
        self.state = state
        self._backend = backend if backend is not None else getattr(disk, "checkpoints", None)
        if self._backend is None:
            raise AgentCoreError("no storage backend available for this core")
        store = self._backend
        self._transport: Any = None
        self._runtime = TaskRuntime(state)
        self._registry = DeviceRegistry(store)
        self._events = EventBus(store)
        self._memory = MemoryStore(store, policy=config.memory_policy)
        self._capabilities = CapabilityRegistry(store)
        self._policy = PolicyEngine()
        self._resolver = CapabilityResolver(default_device=config.default_device)
        self._compiler = ContextCompiler(
            self._memory,
            device_registry=self._registry,
            identity_provider=state.load_identity,
            persona_provider=state.load_persona,
            intent_provider=state.load_intent,
            event_provider=self._events.iter_after,
        )

        self.devices = DeviceService(state, self._registry)
        self.events = EventService(state, self._events, closed_check=lambda: self.closed)
        self.tasks = TaskService(state, self._runtime, self._resolver, self.events,
                                 transport_provider=lambda: self._transport)
        self.memory = MemoryService(state, self._memory)
        self.context = ContextService(state, self._compiler)
        self.closed = False

    # -- construction ---------------------------------------------------------

    @classmethod
    def create(cls, path: str, config: Optional[AgentCoreConfig] = None,
               **kw) -> "AgentCore":
        """Create a brand-new image; fails if the file already exists."""
        config = (config or AgentCoreConfig(**kw)).validate()
        if os.path.exists(path):
            raise AgentCoreError("refusing to overwrite existing image: {0}".format(path))
        from .infrastructure.disk import DataDisk
        DataDisk.create(path, config.size_bytes).close()
        return cls.open(path, config, auto_create=False)

    @classmethod
    def open(cls, path: Optional[str] = None, config: Optional[AgentCoreConfig] = None,
             *, disk: Any = None, backend: Any = None, transport: Any = None,
             policy: Optional[PolicyEngine] = None, **kw) -> "AgentCore":
        """Open (or create) the agent core over an image, a disk or a backend.

        Exactly one storage source may be given: ``path=`` (Core creates/opens the
        image), ``disk=`` (borrow a mounted DataDisk) or ``backend=`` (any object
        with ``get(key, default)``/``set(key, value)``, e.g. ``InMemoryBackend``
        or ``ScopedBackend``).  A borrowed ``backend=`` is never closed by the Core.
        """
        given = [name for name, value in (("path", path), ("disk", disk),
                                          ("backend", backend)) if value is not None]
        if not given:
            raise AgentCoreError("open() needs path=, disk= or backend=")
        if len(given) > 1:
            raise AgentCoreError(
                "open() takes one of path=/disk=/backend=, got: {0}".format(
                    ", ".join(given)))
        config = (config or AgentCoreConfig(**kw)).validate()

        if backend is not None:
            state = CoreState(None, backend=backend)
            try:
                state.mount()
                core = cls(None, config, owns_disk=False, state=state, backend=backend)
                core._bootstrap_identity()
                if policy is not None:
                    core._policy = policy
                core._transport = transport
                return core
            except Exception:
                try:
                    state.close()
                except Exception:
                    pass
                raise

        owns_disk = disk is None
        if owns_disk:
            from .infrastructure.disk import DataDisk
            if not os.path.exists(path):
                if not config.auto_create:
                    raise AgentCoreError("image does not exist: {0}".format(path))
                DataDisk.create(path, config.size_bytes).close()
            disk = DataDisk(path)
            disk.mount()

        state = CoreState(disk)
        try:
            state.mount()
            core = cls(disk, config, owns_disk=owns_disk, state=state,
                       backend=disk.checkpoints)
            core._bootstrap_identity()
            if policy is not None:
                core._policy = policy
            core._transport = transport
            return core
        except Exception:
            if owns_disk:
                try:
                    disk.close()
                except Exception:
                    pass
            raise

    def _bootstrap_identity(self) -> None:
        if self.state.load_identity() is not None:
            return
        identity_kwargs = {}
        if self.config.agent_id:
            identity_kwargs["agent_id"] = self.config.agent_id
        if self.config.continuity_id:
            identity_kwargs["continuity_id"] = self.config.continuity_id
        identity = AgentIdentity.create(self.config.display_name, **identity_kwargs)
        self.state.save_identity(identity)
        self.state.save_persona(PersonaState(
            agent_id=identity.agent_id,
            style=self.config.persona_style,
            language=self.config.language,
            source_event="core.bootstrap",
        ))

    # -- services -------------------------------------------------------------

    @property
    def memory_store(self) -> MemoryStore:
        """Share the live store with an embedding host without a second cache."""
        if self.closed:
            raise AgentCoreError("core is closed")
        return self._memory

    @property
    def identity(self) -> AgentIdentity:
        identity = self.state.load_identity()
        if identity is None:
            raise AgentCoreError("core has no identity")
        return identity

    @property
    def persona(self) -> Optional[PersonaState]:
        return self.state.load_persona()

    def update_persona(self, source_event: str, **changes) -> PersonaState:
        """Persist a validated persona update through the Core facade."""
        return self.state.update_persona(source_event, **changes)

    @property
    def intent(self) -> Optional[IntentState]:
        return self.state.load_intent()

    @property
    def capabilities(self) -> CapabilityRegistry:
        return self._capabilities

    @property
    def policy(self) -> PolicyEngine:
        return self._policy

    def set_intent(self, goal: str, *, priority: int = 50,
                   task_id: Optional[str] = None) -> IntentState:
        intent = IntentState(agent_id=self.identity.agent_id, goal=goal,
                             priority=priority, task_id=task_id).validate()
        return self.state.save_intent(intent)

    # -- lifecycle ------------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        data = self.state.snapshot()
        data["config"] = {
            "agent_id": self.config.agent_id,
            "display_name": self.config.display_name,
            "memory_policy": self.config.memory_policy,
            "default_device": self.config.default_device,
        }
        data["event_topics"] = self._events.topics()
        return data

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.state.close()
        finally:
            if self._owns_disk and self.disk is not None:
                try:
                    self.disk.close()
                except Exception:
                    pass

    def __enter__(self) -> "AgentCore":
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    def __repr__(self) -> str:
        try:
            agent_id = self.identity.agent_id
        except Exception:
            agent_id = "<no identity>"
        return "AgentCore(agent_id={0!r}, closed={1})".format(agent_id, self.closed)
