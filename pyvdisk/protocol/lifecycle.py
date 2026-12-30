"""Node lifecycle: state machine, node descriptor and heartbeat health tracking.

The state vocabulary is owned by :mod:`pyvdisk.core.records` so the wire protocol
and the Core object model can never disagree about what a legal transition is.
Everything here is stdlib-only and serialises to plain JSON-compatible dicts.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, fields, replace
from typing import Any, Dict, List, Optional

from ..core.records import LIFECYCLE_TRANSITIONS, NODE_LIFECYCLE, NODE_TERMINAL
from ..core.schema import lifecycle_table

__all__ = [
    "LifecycleError",
    "NodeHealth",
    "NodeDescriptor",
    "HeartbeatTracker",
    "can_transition",
    "transition",
    "transition_table",
    "NODE_LIFECYCLE",
    "NODE_TERMINAL",
]


class LifecycleError(RuntimeError):
    """Raised when a node lifecycle transition or descriptor violates its contract."""


def _now_ns() -> int:
    return time.time_ns()


def _require_nonempty(value: Any, name: str) -> None:
    if not isinstance(value, str) or value.strip() == "":
        raise LifecycleError("{0} must be a non-empty string".format(name))


def _require_known_state(state: Any, name: str = "lifecycle") -> None:
    if state not in NODE_LIFECYCLE:
        raise LifecycleError("{0} must be one of {1}, got {2!r}".format(
            name, ", ".join(NODE_LIFECYCLE), state))


# --- state machine -----------------------------------------------------------


def can_transition(current: str, target: str) -> bool:
    """True when ``current -> target`` is a legal lifecycle edge."""
    if not isinstance(current, str) or not isinstance(target, str):
        return False
    return target in LIFECYCLE_TRANSITIONS.get(current, set())


def transition(current: str, target: str) -> str:
    """Return ``target`` if the edge is legal, otherwise raise :class:`LifecycleError`."""
    if current not in NODE_LIFECYCLE:
        raise LifecycleError("unknown node lifecycle state {0!r}; cannot transition to {1!r}".format(
            current, target))
    if not can_transition(current, target):
        raise LifecycleError("illegal node transition {0} -> {1}".format(current, target))
    return target


def transition_table() -> Dict[str, List[str]]:
    """Every state mapped to its sorted legal targets (a fresh, modifiable copy)."""
    return {state: list(targets) for state, targets in lifecycle_table().items()}


# --- health ------------------------------------------------------------------


@dataclass
class NodeHealth:
    """Liveness snapshot for one node, produced by :class:`HeartbeatTracker`."""

    status: str = "unknown"           # unknown|healthy|unhealthy|stale
    last_heartbeat_ns: int = 0
    consecutive_misses: int = 0
    detail: str = ""

    def validate(self) -> "NodeHealth":
        if self.status not in ("unknown", "healthy", "unhealthy", "stale"):
            raise LifecycleError("status must be unknown|healthy|unhealthy|stale, got {0!r}".format(
                self.status))
        if not isinstance(self.last_heartbeat_ns, int) or self.last_heartbeat_ns < 0:
            raise LifecycleError("last_heartbeat_ns must be an int >= 0")
        if not isinstance(self.consecutive_misses, int) or self.consecutive_misses < 0:
            raise LifecycleError("consecutive_misses must be an int >= 0")
        if not isinstance(self.detail, str):
            raise LifecycleError("detail must be a string")
        return self

    @property
    def alive(self) -> bool:
        return self.status == "healthy"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "last_heartbeat_ns": self.last_heartbeat_ns,
            "consecutive_misses": self.consecutive_misses,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NodeHealth":
        if not isinstance(data, dict):
            raise LifecycleError("NodeHealth payload must be a dict, got {0}".format(
                type(data).__name__))
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise LifecycleError("NodeHealth got unknown fields: {0}".format(
                ", ".join(sorted(unknown))))
        return cls(**data).validate()

    def copy(self) -> "NodeHealth":
        return replace(self)


# --- descriptor --------------------------------------------------------------


@dataclass
class NodeDescriptor:
    """Wire-level description of one node (an Agent body) and its health."""

    node_id: str
    agent_id: str
    node_type: str
    lifecycle: str = "unconfigured"
    capabilities: List[str] = field(default_factory=list)
    health: NodeHealth = field(default_factory=NodeHealth)
    node_version: str = "1.0.0"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> "NodeDescriptor":
        _require_nonempty(self.node_id, "node_id")
        _require_nonempty(self.agent_id, "agent_id")
        _require_nonempty(self.node_type, "node_type")
        _require_nonempty(self.node_version, "node_version")
        _require_known_state(self.lifecycle)
        if not isinstance(self.capabilities, list):
            raise LifecycleError("capabilities must be a list of strings")
        for capability in self.capabilities:
            _require_nonempty(capability, "capability name")
        if not isinstance(self.health, NodeHealth):
            raise LifecycleError("health must be a NodeHealth instance")
        self.health.validate()
        if not isinstance(self.metadata, dict):
            raise LifecycleError("metadata must be a dict")
        return self

    @property
    def terminal(self) -> bool:
        return self.lifecycle in NODE_TERMINAL

    def can_transition(self, target: str) -> bool:
        return can_transition(self.lifecycle, target)

    def transition(self, target: str) -> "NodeDescriptor":
        """Return a new descriptor in ``target`` state; never mutates ``self``."""
        transition(self.lifecycle, target)
        nxt = self.copy()
        nxt.lifecycle = target
        return nxt.validate()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_id": self.node_id,
            "agent_id": self.agent_id,
            "node_type": self.node_type,
            "lifecycle": self.lifecycle,
            "capabilities": list(self.capabilities),
            "health": self.health.to_dict(),
            "node_version": self.node_version,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NodeDescriptor":
        if not isinstance(data, dict):
            raise LifecycleError("NodeDescriptor payload must be a dict, got {0}".format(
                type(data).__name__))
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise LifecycleError("NodeDescriptor got unknown fields: {0}".format(
                ", ".join(sorted(unknown))))
        payload = dict(data)
        health = payload.get("health", NodeHealth())
        if isinstance(health, dict):
            payload["health"] = NodeHealth.from_dict(health)
        capabilities = payload.get("capabilities", [])
        payload["capabilities"] = list(capabilities)
        metadata = payload.get("metadata", {})
        payload["metadata"] = dict(metadata)
        return cls(**payload).validate()

    def copy(self) -> "NodeDescriptor":
        return type(self).from_dict(self.to_dict())


# --- heartbeat ---------------------------------------------------------------


class HeartbeatTracker:
    """Tracks per-node liveness and turns missed heartbeats into lifecycle advice.

    A heartbeat older than ``timeout_ns`` marks the node ``stale`` and counts one
    miss per :meth:`check`; ``miss_threshold`` consecutive misses are enough for
    :meth:`suggest_lifecycle` to recommend ``degraded``. Any heartbeat that is
    still inside the timeout window resets the counter and reports ``healthy``.
    """

    def __init__(self, timeout_ns: int = 10_000_000_000, miss_threshold: int = 3) -> None:
        if not isinstance(timeout_ns, int) or timeout_ns <= 0:
            raise LifecycleError("timeout_ns must be a positive int")
        if not isinstance(miss_threshold, int) or miss_threshold < 1:
            raise LifecycleError("miss_threshold must be an int >= 1")
        self.timeout_ns = timeout_ns
        self.miss_threshold = miss_threshold
        self._nodes: Dict[str, NodeHealth] = {}

    def observe(self, node_id: str, now_ns: Optional[int] = None) -> NodeHealth:
        """Record a heartbeat now and return the resulting healthy snapshot."""
        _require_nonempty(node_id, "node_id")
        now = _now_ns() if now_ns is None else int(now_ns)
        health = NodeHealth(status="healthy", last_heartbeat_ns=now,
                            consecutive_misses=0, detail="")
        self._nodes[node_id] = health
        return health.copy()

    def check(self, node_id: str, now_ns: Optional[int] = None) -> NodeHealth:
        """Evaluate liveness, persisting the miss counter for a known node."""
        _require_nonempty(node_id, "node_id")
        health = self._nodes.get(node_id)
        if health is None:
            return NodeHealth(status="unknown", detail="no heartbeat observed")
        now = _now_ns() if now_ns is None else int(now_ns)
        elapsed = max(0, now - health.last_heartbeat_ns)
        if elapsed > self.timeout_ns:
            health.status = "stale"
            health.consecutive_misses += 1
            health.detail = "no heartbeat for {0} ns (timeout {1} ns)".format(
                elapsed, self.timeout_ns)
        else:
            health.status = "healthy"
            health.consecutive_misses = 0
            health.detail = ""
        self._nodes[node_id] = health
        return health.copy()

    def suggest_lifecycle(self, node_id: str, current: str,
                          now_ns: Optional[int] = None) -> str:
        """Lifecycle advice for ``current`` based on the latest health snapshot."""
        health = self.check(node_id, now_ns)
        if current == "active":
            if health.consecutive_misses >= self.miss_threshold:
                return "degraded"
            return current
        if current in ("degraded", "recovering"):
            if health.status == "healthy":
                return "active"
            return current
        return current

    def forget(self, node_id: str) -> None:
        self._nodes.pop(node_id, None)

    def nodes(self) -> List[str]:
        return list(self._nodes)

    def __len__(self) -> int:
        return len(self._nodes)

    def __contains__(self, node_id: object) -> bool:
        return node_id in self._nodes
