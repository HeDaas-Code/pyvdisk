"""Agent Core object model: identity, persona, intent, device, memory, task.

Stdlib-only, dependency-free. Every object is versioned and carries provenance so
that a Central Agent Core can keep one continuous identity across many devices.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = 1

# --- lifecycle / status vocabularies -----------------------------------------

NODE_LIFECYCLE = ("unconfigured", "inactive", "active", "degraded", "recovering", "finalized")
NODE_TERMINAL = ("finalized",)
LIFECYCLE_TRANSITIONS = {
    "unconfigured": {"inactive", "finalized"},
    "inactive": {"active", "unconfigured", "finalized"},
    "active": {"degraded", "inactive", "finalized"},
    "degraded": {"recovering", "inactive", "finalized"},
    "recovering": {"active", "degraded", "finalized"},
    "finalized": set(),
}

TASK_STATES = ("created", "planned", "running", "waiting", "recovering", "completed", "failed", "cancelled")
TASK_TERMINAL = ("completed", "failed", "cancelled")
TASK_TRANSITIONS = {
    "created": {"planned", "cancelled", "failed"},
    "planned": {"running", "cancelled", "failed"},
    "running": {"waiting", "recovering", "completed", "failed", "cancelled"},
    "waiting": {"running", "failed", "cancelled"},
    "recovering": {"running", "failed", "cancelled"},
    "completed": set(),
    "failed": {"recovering"},
    "cancelled": set(),
}

STEP_STATES = ("pending", "ready", "running", "waiting", "succeeded", "failed", "skipped", "cancelled")

MEMORY_TYPES = ("semantic", "episodic", "preference", "relationship", "experience")

MEMORY_PREDICATES = (
    "is", "has", "prefers", "knows", "owns", "located_at",
    "works_on", "related_to", "travel_to", "scheduled_for", "learned",
)


class SchemaError(ValueError):
    """Raised when a Core object violates its own contract."""


def _now_ns() -> int:
    return time.time_ns()


def new_id(prefix: str) -> str:
    """Stable, sortable-by-prefix identifier."""
    return "{0}-{1}".format(prefix, uuid.uuid4().hex[:16])


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise SchemaError(message)


def _check_enum(value: str, allowed, name: str) -> None:
    _check(value in allowed, "{0} must be one of {1}, got {2!r}".format(name, ", ".join(allowed), value))


def _check_nonempty(value: Any, name: str) -> None:
    _check(isinstance(value, str) and value.strip() != "", "{0} must be a non-empty string".format(name))


# --- base --------------------------------------------------------------------


@dataclass
class CoreObject:
    """Common serialization + provenance behaviour for every Core object."""

    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]):
        fields = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - fields
        if unknown:
            raise SchemaError("{0} got unknown fields: {1}".format(
                cls.__name__, ", ".join(sorted(unknown))))
        return cls(**data)

    def copy(self):
        return type(self).from_dict(self.to_dict())


# --- identity ----------------------------------------------------------------


@dataclass
class AgentIdentity(CoreObject):
    """The one durable identity shared by every device body."""

    agent_id: str = ""
    continuity_id: str = ""
    display_name: str = ""
    created_at_ns: int = field(default_factory=_now_ns)
    updated_at_ns: int = field(default_factory=_now_ns)
    version: int = 1
    persona_ref: str = "/.core/persona.json"
    source: str = "agent.core"

    @classmethod
    def create(cls, display_name: str, agent_id: Optional[str] = None, **kw) -> "AgentIdentity":
        _check_nonempty(display_name, "display_name")
        agent_id = agent_id or ("agent." + uuid.uuid4().hex[:8])
        ident = cls(
            agent_id=agent_id,
            continuity_id=kw.pop("continuity_id", "continuity-" + uuid.uuid4().hex[:12]),
            display_name=display_name,
            **kw
        )
        ident.validate()
        return ident

    def validate(self) -> "AgentIdentity":
        _check_nonempty(self.agent_id, "agent_id")
        _check_nonempty(self.continuity_id, "continuity_id")
        _check_nonempty(self.display_name, "display_name")
        _check(isinstance(self.version, int) and self.version >= 1, "version must be >= 1")
        return self


# --- persona -----------------------------------------------------------------


@dataclass
class PersonaState(CoreObject):
    """Long-lived behavioural configuration. Only the Core may write this."""

    agent_id: str = ""
    version: int = 1
    language: str = "zh-CN"
    style: str = "direct"
    detail_level: str = "high"
    planning_style: str = "structured"
    values: List[str] = field(default_factory=list)
    updated_at_ns: int = field(default_factory=_now_ns)
    source_event: str = ""

    def validate(self) -> "PersonaState":
        _check_nonempty(self.agent_id, "agent_id")
        _check_enum(self.style, ("direct", "warm", "neutral", "formal"), "style")
        _check_enum(self.detail_level, ("low", "medium", "high"), "detail_level")
        _check_enum(self.planning_style, ("structured", "exploratory", "minimal"), "planning_style")
        _check(isinstance(self.version, int) and self.version >= 1, "version must be >= 1")
        return self

    def bump(self, source_event: str, **changes) -> "PersonaState":
        nxt = self.copy()
        for key, value in changes.items():
            if key not in self.__dataclass_fields__:
                raise SchemaError("persona has no field {0}".format(key))
            setattr(nxt, key, value)
        nxt.version = self.version + 1
        nxt.updated_at_ns = _now_ns()
        nxt.source_event = source_event
        return nxt.validate()


# --- intent ------------------------------------------------------------------


@dataclass
class IntentState(CoreObject):
    """What the Agent is currently trying to do, across all bodies."""

    agent_id: str = ""
    intent_id: str = field(default_factory=lambda: new_id("intent"))
    goal: str = ""
    status: str = "active"
    priority: int = 50
    task_id: Optional[str] = None
    created_at_ns: int = field(default_factory=_now_ns)
    updated_at_ns: int = field(default_factory=_now_ns)
    version: int = 1
    source_event: str = ""

    def validate(self) -> "IntentState":
        _check_nonempty(self.agent_id, "agent_id")
        _check_nonempty(self.goal, "goal")
        _check_enum(self.status, ("active", "paused", "satisfied", "abandoned"), "status")
        _check(isinstance(self.priority, int) and 0 <= self.priority <= 100, "priority must be 0..100")
        return self


# --- device ------------------------------------------------------------------


@dataclass
class DeviceRecord(CoreObject):
    """A body of the Agent, not an independent agent."""

    device_id: str = ""
    agent_id: str = ""
    device_type: str = "generic"
    platform: str = ""
    lifecycle: str = "unconfigured"
    capabilities: List[str] = field(default_factory=list)
    sensors: List[str] = field(default_factory=list)
    actuators: List[str] = field(default_factory=list)
    last_event_seq: int = 0
    last_heartbeat_ns: int = 0
    node_version: str = "1.0.0"
    registered_at_ns: int = field(default_factory=_now_ns)
    updated_at_ns: int = field(default_factory=_now_ns)
    version: int = 1
    metadata: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> "DeviceRecord":
        _check_nonempty(self.device_id, "device_id")
        _check_nonempty(self.agent_id, "agent_id")
        _check_enum(self.lifecycle, NODE_LIFECYCLE, "lifecycle")
        _check(self.last_event_seq >= 0, "last_event_seq must be >= 0")
        for cap in self.capabilities:
            _check_nonempty(cap, "capability name")
        return self

    def can_transition(self, target: str) -> bool:
        return target in LIFECYCLE_TRANSITIONS.get(self.lifecycle, set())

    def transition(self, target: str) -> "DeviceRecord":
        if not self.can_transition(target):
            raise SchemaError("illegal device transition {0} -> {1}".format(self.lifecycle, target))
        nxt = self.copy()
        nxt.lifecycle = target
        nxt.version = self.version + 1
        nxt.updated_at_ns = _now_ns()
        return nxt.validate()


# --- memory ------------------------------------------------------------------


@dataclass
class MemoryRecord(CoreObject):
    """One durable fact with provenance, validity window and supersede chain."""

    agent_id: str = ""
    memory_id: str = field(default_factory=lambda: new_id("mem"))
    type: str = "semantic"
    subject: str = ""
    predicate: str = ""
    object: str = ""
    content: str = ""
    source_event: str = ""
    source_device: str = ""
    valid_from_ns: int = field(default_factory=_now_ns)
    valid_to_ns: Optional[int] = None
    version: int = 1
    supersedes: Optional[str] = None
    superseded_by: Optional[str] = None
    embedding_ref: Optional[str] = None
    confidence: float = 1.0
    created_at_ns: int = field(default_factory=_now_ns)
    updated_at_ns: int = field(default_factory=_now_ns)

    def validate(self) -> "MemoryRecord":
        _check_nonempty(self.agent_id, "agent_id")
        _check_nonempty(self.memory_id, "memory_id")
        _check_enum(self.type, MEMORY_TYPES, "type")
        _check_nonempty(self.subject, "subject")
        _check_nonempty(self.predicate, "predicate")
        _check_nonempty(self.object, "object")
        _check_nonempty(self.content, "content")
        _check(0.0 <= float(self.confidence) <= 1.0, "confidence must be 0..1")
        if self.valid_to_ns is not None:
            _check(self.valid_to_ns >= self.valid_from_ns, "valid_to must be >= valid_from")
        _check(self.supersedes != self.memory_id or self.supersedes is None,
               "a memory record cannot supersede itself")
        return self

    @property
    def active(self) -> bool:
        return self.valid_to_ns is None and self.superseded_by is None

    def key(self) -> str:
        return "{0}|{1}|{2}".format(self.subject, self.predicate, self.object)


# --- task --------------------------------------------------------------------


@dataclass
class TaskStep:
    """One node of a task graph, bound to a capability and a target device."""

    step_id: str = ""
    capability: str = ""
    target_device: Optional[str] = None
    status: str = "pending"
    depends_on: List[str] = field(default_factory=list)
    input: Dict[str, Any] = field(default_factory=dict)
    output_ref: Optional[str] = None
    run_id: Optional[str] = None
    attempts: int = 0
    max_retries: int = 2
    timeout_ms: Optional[int] = None

    def validate(self) -> "TaskStep":
        _check_nonempty(self.step_id, "step_id")
        _check_nonempty(self.capability, "capability")
        _check_enum(self.status, STEP_STATES, "status")
        _check(self.attempts >= 0, "attempts must be >= 0")
        _check(self.max_retries >= 0, "max_retries must be >= 0")
        return self

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskStep":
        known = set(cls.__dataclass_fields__)
        unknown = set(data) - known
        if unknown:
            raise SchemaError("TaskStep got unknown fields: {0}".format(", ".join(sorted(unknown))))
        return cls(**data)


@dataclass
class TaskRecord(CoreObject):
    """A cross-device goal that survives restarts and device churn."""

    agent_id: str = ""
    task_id: str = field(default_factory=lambda: new_id("task"))
    goal: str = ""
    status: str = "created"
    steps: List[TaskStep] = field(default_factory=list)
    checkpoint: Optional[str] = None
    artifacts: List[str] = field(default_factory=list)
    priority: int = 50
    created_at_ns: int = field(default_factory=_now_ns)
    updated_at_ns: int = field(default_factory=_now_ns)
    version: int = 1
    source_event: str = ""

    def validate(self) -> "TaskRecord":
        _check_nonempty(self.agent_id, "agent_id")
        _check_nonempty(self.task_id, "task_id")
        _check_nonempty(self.goal, "goal")
        _check_enum(self.status, TASK_STATES, "status")
        ids = [s.step_id for s in self.steps]
        _check(len(ids) == len(set(ids)), "duplicate step_id in task")
        for step in self.steps:
            step.validate()
            for dep in step.depends_on:
                _check(dep in ids, "step {0} depends on unknown step {1}".format(step.step_id, dep))
        _check(not _has_cycle(self.steps), "task step graph contains a cycle")
        return self

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskRecord":
        known = set(cls.__dataclass_fields__) - {"steps"}
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise SchemaError("TaskRecord got unknown fields: {0}".format(", ".join(sorted(unknown))))
        payload = {k: v for k, v in data.items() if k in known}
        payload["steps"] = [TaskStep.from_dict(s) for s in data.get("steps", [])]
        return cls(**payload)

    def step(self, step_id: str) -> TaskStep:
        for item in self.steps:
            if item.step_id == step_id:
                return item
        raise KeyError(step_id)

    def ready_steps(self) -> List[TaskStep]:
        """Steps whose dependencies all succeeded."""
        done = {s.step_id for s in self.steps if s.status in ("succeeded", "skipped")}
        return [s for s in self.steps
                if s.status in ("pending", "ready") and all(d in done for d in s.depends_on)]

    def can_transition(self, target: str) -> bool:
        return target in TASK_TRANSITIONS.get(self.status, set())

    def transition(self, target: str, source_event: str = "") -> "TaskRecord":
        if not self.can_transition(target):
            raise SchemaError("illegal task transition {0} -> {1}".format(self.status, target))
        nxt = self.copy()
        nxt.status = target
        nxt.version = self.version + 1
        nxt.updated_at_ns = _now_ns()
        if source_event:
            nxt.source_event = source_event
        return nxt.validate()

    def copy(self) -> "TaskRecord":
        return TaskRecord.from_dict(self.to_dict())

    def with_step(self, step: TaskStep) -> "TaskRecord":
        nxt = self.copy()
        for index, existing in enumerate(nxt.steps):
            if existing.step_id == step.step_id:
                nxt.steps[index] = step
                nxt.version = self.version + 1
                nxt.updated_at_ns = _now_ns()
                return nxt.validate()
        raise KeyError(step.step_id)


@dataclass
class RunAttempt(CoreObject):
    """One concrete attempt at one step on one device."""

    run_id: str = field(default_factory=lambda: new_id("run"))
    task_id: str = ""
    step_id: str = ""
    device_id: Optional[str] = None
    status: str = "pending"
    attempt: int = 0
    idempotency_key: Optional[str] = None
    request_id: Optional[str] = None
    result_ref: Optional[str] = None
    error_ref: Optional[str] = None
    feedback: List[Dict[str, Any]] = field(default_factory=list)
    created_at_ns: int = field(default_factory=_now_ns)
    started_at_ns: Optional[int] = None
    finished_at_ns: Optional[int] = None
    updated_at_ns: int = field(default_factory=_now_ns)
    version: int = 1

    def validate(self) -> "RunAttempt":
        _check_nonempty(self.task_id, "task_id")
        _check_nonempty(self.step_id, "step_id")
        _check_enum(self.status, ("pending", "running", "succeeded", "failed", "cancelled"), "status")
        _check(self.attempt >= 0, "attempt must be >= 0")
        return self


def _has_cycle(steps: List[TaskStep]) -> bool:
    graph = {s.step_id: list(s.depends_on) for s in steps}
    state: Dict[str, int] = {}

    def visit(node: str) -> bool:
        mark = state.get(node, 0)
        if mark == 1:
            return True
        if mark == 2:
            return False
        state[node] = 1
        for dep in graph.get(node, []):
            if visit(dep):
                return True
        state[node] = 2
        return False

    return any(visit(node) for node in graph)


__all__ = [
    "SCHEMA_VERSION", "SchemaError", "new_id",
    "NODE_LIFECYCLE", "NODE_TERMINAL", "LIFECYCLE_TRANSITIONS",
    "TASK_STATES", "TASK_TERMINAL", "TASK_TRANSITIONS", "STEP_STATES",
    "MEMORY_TYPES", "MEMORY_PREDICATES",
    "CoreObject", "AgentIdentity", "PersonaState", "IntentState",
    "DeviceRecord", "MemoryRecord", "TaskStep", "TaskRecord", "RunAttempt",
]
