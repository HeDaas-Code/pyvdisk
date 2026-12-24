"""Agent Core event bus: per-topic sequencing, idempotent append, replay.

The bus is the append-only spine every other Agent Core object hangs off: a
persona bump, a task transition and a memory write all become one envelope on a
topic. It is stdlib-only and stores plain JSON-ready dicts, so any backend with
``get``/``set`` can persist it.

Wire format
-----------
Events are :class:`pyvdisk.protocol.envelopes.EventEnvelope` when that module is
importable. Until it lands, the bus falls back to a local dict-backed view with
the same surface (``to_dict`` / ``from_dict`` / attribute access), so callers can
be written once and keep working either way.

Semantics
---------
* ``sequence`` is per topic, starts at 1 and never rewinds.
* A duplicate ``event_id`` is idempotent: the existing event is returned and no
  sequence number is consumed.
* ``capacity`` is a global bound. Overflow evicts whole events oldest-first and
  counts them in :attr:`EventBus.dropped`.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = ["EventError", "SequenceViolation", "EventBus"]

BACKEND_KEY = "__events__"

_NULLABLE_IDS = ("device_id", "task_id", "step_id", "causation_id")


# --- errors ------------------------------------------------------------------


class EventError(RuntimeError):
    """Raised when the event bus cannot honour its contract."""


class SequenceViolation(EventError):
    """Raised when stored sequence numbers are not strictly increasing."""


# --- envelope adapter --------------------------------------------------------


class _DictEnvelope:
    """Minimal stand-in for EventEnvelope until the protocol module lands."""

    __slots__ = (
        "event_id", "sequence", "topic", "type", "source_node", "agent_id",
        "device_id", "task_id", "step_id", "causation_id", "timestamp_ns",
        "payload", "schema_version",
    )

    def __init__(
        self,
        event_id: str,
        sequence: int,
        topic: str,
        type: str,
        source_node: str,
        agent_id: str,
        device_id: Optional[str] = None,
        task_id: Optional[str] = None,
        step_id: Optional[str] = None,
        causation_id: Optional[str] = None,
        timestamp_ns: int = 0,
        payload: Optional[Dict[str, Any]] = None,
        schema_version: int = 1,
    ) -> None:
        self.event_id = event_id
        self.sequence = sequence
        self.topic = topic
        self.type = type
        self.source_node = source_node
        self.agent_id = agent_id
        self.device_id = device_id
        self.task_id = task_id
        self.step_id = step_id
        self.causation_id = causation_id
        self.timestamp_ns = timestamp_ns
        self.payload = dict(payload or {})
        self.schema_version = schema_version

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "sequence": self.sequence,
            "topic": self.topic,
            "type": self.type,
            "source_node": self.source_node,
            "agent_id": self.agent_id,
            "device_id": self.device_id,
            "task_id": self.task_id,
            "step_id": self.step_id,
            "causation_id": self.causation_id,
            "timestamp_ns": self.timestamp_ns,
            "payload": dict(self.payload),
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "_DictEnvelope":
        known = {name: data[name] for name in cls.__slots__ if name in data}
        return cls(**known)  # type: ignore[arg-type]


def _protocol():
    """Return the protocol module's (EventEnvelope, make_event) or (None, None)."""
    try:  # pragma: no cover - exercised only once the module exists
        from ..protocol.envelopes import EventEnvelope, make_event  # noqa: F401
    except Exception:
        return None, None
    return EventEnvelope, make_event


def _to_dict(event: Any) -> Dict[str, Any]:
    if isinstance(event, dict):
        return dict(event)
    to_dict = getattr(event, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    fields = _DictEnvelope.__slots__
    return {name: getattr(event, name) for name in fields}


def _field(event: Any, name: str) -> Any:
    if isinstance(event, dict):
        return event.get(name)
    return getattr(event, name, None)


def _build(
    *,
    event_id: str,
    sequence: int,
    topic: str,
    type: str,
    source_node: str,
    agent_id: str,
    payload: Optional[Dict[str, Any]],
    ids: Dict[str, Optional[str]],
) -> Any:
    _, make_event = _protocol()
    if make_event is not None:
        kwargs = {"event_id": event_id}
        kwargs.update({k: v for k, v in ids.items() if v is not None})
        return make_event(
            topic, type, source_node, agent_id, dict(payload or {}),
            sequence=sequence, **kwargs
        )
    return _DictEnvelope(
        event_id=event_id,
        sequence=sequence,
        topic=topic,
        type=type,
        source_node=source_node,
        agent_id=agent_id,
        device_id=ids.get("device_id"),
        task_id=ids.get("task_id"),
        step_id=ids.get("step_id"),
        causation_id=ids.get("causation_id"),
        timestamp_ns=time.time_ns(),
        payload=dict(payload or {}),
        schema_version=1,
    )


def _restore(data: Dict[str, Any]) -> Any:
    envelope_cls, _ = _protocol()
    if envelope_cls is not None:
        try:
            return envelope_cls.from_dict(data)
        except Exception:
            pass
    return _DictEnvelope.from_dict(data)


# --- bus ---------------------------------------------------------------------


class EventBus:
    """Append-only, per-topic sequenced event log with replay and persistence."""

    def __init__(self, backend: Optional[Any] = None, capacity: int = 100_000) -> None:
        if capacity < 1:
            raise EventError("capacity must be >= 1")
        self.backend = backend
        self.capacity = int(capacity)
        self.dropped = 0
        self._events: Dict[str, List[Any]] = {}
        self._log: List[Tuple[str, Any]] = []
        self._by_id: Dict[str, Any] = {}
        self._last: Dict[str, int] = {}
        self._floor: Dict[str, int] = {}
        self._load()

    # -- persistence ------------------------------------------------------

    def _load(self) -> None:
        if self.backend is None:
            return
        try:
            raw = self.backend.get(BACKEND_KEY)
        except Exception:
            raw = None
        if not raw:
            return
        if not isinstance(raw, dict):
            raise EventError("backend {0!r} is not a topic map".format(BACKEND_KEY))
        for topic, records in raw.items():
            seqs: List[int] = []
            for record in records or []:
                event = _restore(dict(record))
                self._events.setdefault(topic, []).append(event)
                self._log.append((topic, event))
                self._by_id[_field(event, "event_id")] = event
                seqs.append(int(_field(event, "sequence") or 0))
            if seqs != sorted(set(seqs)):
                raise SequenceViolation(
                    "topic {0!r} restored with non-increasing sequences: {1}".format(topic, seqs)
                )
            self._last[topic] = seqs[-1] if seqs else 0
        self._enforce_capacity()

    def _persist(self) -> None:
        if self.backend is None:
            return
        payload = {
            topic: [_to_dict(event) for event in events]
            for topic, events in self._events.items()
        }
        setter = getattr(self.backend, "set", None)
        if setter is None:
            raise EventError("backend has no set(key, value)")
        setter(BACKEND_KEY, payload)

    # -- internal ---------------------------------------------------------

    def _enforce_capacity(self) -> None:
        while len(self._log) > self.capacity:
            topic, event = self._log.pop(0)
            bucket = self._events.get(topic, [])
            if bucket and bucket[0] is event:
                bucket.pop(0)
            elif event in bucket:
                bucket.remove(event)
            seq = int(_field(event, "sequence") or 0)
            if seq > self._floor.get(topic, 0):
                self._floor[topic] = seq
            self._by_id.pop(_field(event, "event_id"), None)
            self.dropped += 1

    def _topic_events(self, topic: str) -> List[Any]:
        return self._events.setdefault(topic, [])

    def topics(self) -> List[str]:
        """Return known topic names in deterministic order."""
        return sorted(self._events)

    # -- write ------------------------------------------------------------

    def append(
        self,
        topic: str,
        type: str,
        source_node: str,
        agent_id: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        device_id: Optional[str] = None,
        task_id: Optional[str] = None,
        step_id: Optional[str] = None,
        causation_id: Optional[str] = None,
        event_id: Optional[str] = None,
    ) -> Any:
        if not topic:
            raise EventError("topic must be a non-empty string")
        if not type:
            raise EventError("type must be a non-empty string")
        if not agent_id:
            raise EventError("agent_id must be a non-empty string")

        event_id = event_id or ("evt-" + uuid.uuid4().hex[:16])
        existing = self._by_id.get(event_id)
        if existing is not None:
            return existing

        sequence = self._last.get(topic, 0) + 1
        if sequence <= self._floor.get(topic, 0):
            raise SequenceViolation(
                "topic {0!r} would reuse sequence {1} (floor {2})".format(
                    topic, sequence, self._floor.get(topic, 0))
            )

        event = _build(
            event_id=event_id,
            sequence=sequence,
            topic=topic,
            type=type,
            source_node=source_node,
            agent_id=agent_id,
            payload=payload,
            ids={
                "device_id": device_id,
                "task_id": task_id,
                "step_id": step_id,
                "causation_id": causation_id,
            },
        )
        self._topic_events(topic).append(event)
        self._log.append((topic, event))
        self._by_id[event_id] = event
        self._last[topic] = sequence
        self._enforce_capacity()
        self._persist()
        return event

    # -- read -------------------------------------------------------------

    def read(
        self,
        topic: Optional[str] = None,
        after_seq: int = 0,
        limit: int = 100,
        agent_id: Optional[str] = None,
    ) -> List[Any]:
        if limit <= 0:
            return []
        if topic is None:
            source = [event for _, event in self._log]
        else:
            source = list(self._events.get(topic, ()))
        result: List[Any] = []
        for event in source:
            if int(_field(event, "sequence") or 0) <= after_seq:
                continue
            if agent_id is not None and _field(event, "agent_id") != agent_id:
                continue
            result.append(event)
            if len(result) >= limit:
                break
        return result

    def replay(self, topic: str, handler: Callable[[Any], None], after_seq: int = 0) -> int:
        if handler is None:
            raise EventError("handler is required")
        seen = 0
        for event in list(self._events.get(topic, ())):
            if int(_field(event, "sequence") or 0) <= after_seq:
                continue
            handler(event)
            seen += 1
        return seen

    def last_seq(self, topic: Optional[str] = None) -> int:
        if topic is not None:
            return self._last.get(topic, 0)
        return max(self._last.values()) if self._last else 0

    def verify(self, topic: Optional[str] = None) -> bool:
        topics = [topic] if topic is not None else sorted(self._events)
        for name in topics:
            events = self._events.get(name, [])
            seqs = [int(_field(event, "sequence") or 0) for event in events]
            floor = self._floor.get(name, 0)
            expected = list(range(floor + 1, floor + 1 + len(seqs)))
            if seqs != expected:
                return False
            last = self._last.get(name, 0)
            if seqs:
                if seqs[-1] != last:
                    return False
            elif last != floor:
                return False
            ids = [_field(event, "event_id") for event in events]
            if len(ids) != len(set(ids)):
                return False
        return True

    def by_id(self, event_id: str) -> Optional[Any]:
        return self._by_id.get(event_id)

    def count(self, topic: Optional[str] = None) -> int:
        if topic is not None:
            return len(self._events.get(topic, ()))
        return len(self._log)

    # -- maintenance ------------------------------------------------------

    def truncate(self, topic: str, upto_seq: int) -> int:
        bucket = self._events.get(topic)
        if not bucket:
            return 0
        removed = [event for event in bucket if int(_field(event, "sequence") or 0) <= upto_seq]
        if not removed:
            return 0
        remaining = [event for event in bucket if int(_field(event, "sequence") or 0) > upto_seq]
        for event in removed:
            event_id = _field(event, "event_id")
            self._by_id.pop(event_id, None)
        removed_ids = {id(event) for event in removed}
        self._log = [
            (name, event) for name, event in self._log
            if not (name == topic and id(event) in removed_ids)
        ]
        self._events[topic] = remaining
        high = max(int(_field(event, "sequence") or 0) for event in removed)
        if high > self._floor.get(topic, 0):
            self._floor[topic] = high
        self._persist()
        return len(removed)
