"""Agent Core event bus: per-topic sequencing, idempotent append, replay.

The bus is the append-only spine every other Agent Core object hangs off: a
persona bump, a task transition and a memory write all become one envelope on a
topic. It is stdlib-only and stores plain JSON-ready dicts, so any backend with
``get``/``set`` can persist it.

Appends and restores both use the protocol's validated EventEnvelope.
The backend stores a topic map of plain dictionaries. The empty string
(never a valid topic) carries the retained floors and cross-topic order.
A legacy topic map is readable without metadata.

Semantics
---------
* ``sequence`` is per topic, starts at 1 and never rewinds.
* A duplicate ``event_id`` is idempotent: the existing event is returned and no
  sequence number is consumed.
* ``capacity`` is a global bound. Overflow evicts whole events oldest-first and
  counts them in :attr:`EventBus.dropped`.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import Any, Callable, Dict, Iterator, List, Optional

from ..protocol.envelopes import EnvelopeError, EventEnvelope, make_event

__all__ = ["EventError", "SequenceViolation", "ReplayGap", "EventIngestResult", "EventBus"]

BACKEND_KEY = "__events__"


# --- errors ------------------------------------------------------------------


class EventError(RuntimeError):
    """Raised when the event bus cannot honour its contract."""


class SequenceViolation(EventError):
    """Raised when stored sequence numbers are not strictly increasing."""


class ReplayGap(EventError):
    """Raised when an ingested device event skips the durable cursor."""

    def __init__(self, topic: str, expected: int, received: int, cursor: int) -> None:
        self.topic = topic
        self.expected = expected
        self.received = received
        self.cursor = cursor
        super().__init__(
            "event gap on {0!r}: expected {1}, received {2}".format(
                topic, expected, received
            )
        )


@dataclass(frozen=True)
class EventIngestResult:
    """Result of a durable event ingest operation."""

    event: Optional[EventEnvelope]
    source_sequence: int
    local_sequence: int
    cursor: int
    duplicate: bool = False


class EventBus:
    """Append-only, per-topic sequenced event log with replay and persistence."""

    def __init__(self, backend: Optional[Any] = None, capacity: int = 100_000) -> None:
        if capacity < 1:
            raise EventError("capacity must be >= 1")
        self.backend = backend
        self.capacity = int(capacity)
        self.dropped = 0
        self._events: Dict[str, List[EventEnvelope]] = {}
        self._log: List[EventEnvelope] = []
        self._by_id: Dict[str, EventEnvelope] = {}
        self._last: Dict[str, int] = {}
        self._floor: Dict[str, int] = {}
        self._ingest_cursors: Dict[str, Dict[str, int]] = {}
        self._ingest_events: Dict[str, Dict[str, Any]] = {}
        self._load()

    # -- persistence ------------------------------------------------------

    def _load(self) -> None:
        if self.backend is None:
            return
        raw = self.backend.get(BACKEND_KEY)
        if raw is None:
            return
        if not isinstance(raw, dict):
            raise EventError("backend {0!r} is not a topic map".format(BACKEND_KEY))
        meta = raw.get("", {})
        if not isinstance(meta, dict) or set(meta) - {"floor", "order", "ingest"}:
            raise EventError("invalid event metadata")
        floors = meta.get("floor", {})
        if not isinstance(floors, dict):
            raise EventError("invalid event floors")
        for topic, floor in floors.items():
            if not isinstance(topic, str) or not topic or type(floor) is not int or floor < 0:
                raise EventError("invalid event floor")
            self._floor[topic] = self._last[topic] = floor
            self._events[topic] = []
        self._ingest_cursors = {}
        self._ingest_events = {}
        ingest = meta.get("ingest", {})
        if ingest:
            if not isinstance(ingest, dict) or set(ingest) - {"cursors", "events"}:
                raise EventError("invalid event ingest metadata")
            cursors = ingest.get("cursors", {})
            ingested = ingest.get("events", {})
            if not isinstance(cursors, dict) or not isinstance(ingested, dict):
                raise EventError("invalid event ingest metadata")
            for device_id, topics in cursors.items():
                if not isinstance(device_id, str) or not device_id or not isinstance(topics, dict):
                    raise EventError("invalid event ingest cursor table")
                checked = {}
                for topic, sequence in topics.items():
                    if (not isinstance(topic, str) or not topic
                            or type(sequence) is not int or sequence < 0):
                        raise EventError("invalid event ingest cursor")
                    checked[topic] = sequence
                self._ingest_cursors[device_id] = checked
            for event_id, record in ingested.items():
                if not isinstance(event_id, str) or not event_id or not isinstance(record, dict):
                    raise EventError("invalid event ingest record")
                device_id = record.get("device_id")
                topic = record.get("topic")
                source_sequence = record.get("source_sequence")
                local_sequence = record.get("local_sequence")
                if (not isinstance(device_id, str) or not device_id
                        or not isinstance(topic, str) or not topic
                        or type(source_sequence) is not int or source_sequence < 1
                        or type(local_sequence) is not int or local_sequence < 1):
                    raise EventError("invalid event ingest record")
                self._ingest_events[event_id] = {
                    "device_id": device_id,
                    "topic": topic,
                    "source_sequence": source_sequence,
                    "local_sequence": local_sequence,
                }
        for topic, records in raw.items():
            if topic == "":
                continue
            if not isinstance(topic, str) or not topic or not isinstance(records, list):
                raise EventError("invalid event list for topic {0!r}".format(topic))
            previous = self._floor.get(topic, 0)
            for index, record in enumerate(records):
                try:
                    event = EventEnvelope.from_dict(record)
                except EnvelopeError as exc:
                    raise EventError(
                        "invalid event in topic {0!r} at index {1}: {2}".format(topic, index, exc)
                    ) from exc
                if event.topic != topic or event.event_id in self._by_id:
                    raise EventError("misplaced or duplicate event in topic {0!r}".format(topic))
                if event.sequence <= previous:
                    raise SequenceViolation(
                        "topic {0!r} restored sequence {1} after {2}".format(
                            topic, event.sequence, previous)
                    )
                self._index(event)
                previous = event.sequence
        if "order" in meta:
            order = meta["order"]
            if not isinstance(order, list) or len(order) != len(self._log):
                raise EventError("invalid event order")
            streams = {key: iter(rows) for key, rows in self._events.items()}
            try:
                self._log = [next(streams[key]) for key in order]
            except (KeyError, StopIteration, TypeError) as exc:
                raise EventError("inconsistent event order") from exc
        self._enforce_capacity()

    def _persist(self, log: List[EventEnvelope], floor: Dict[str, int],
                 ingest_cursors: Optional[Dict[str, Dict[str, int]]] = None,
                 ingest_events: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        if self.backend is None:
            return
        payload = {}
        for event in log:
            payload.setdefault(event.topic, []).append(event.to_dict())
        # The checkpoint backend sorts JSON keys. A per-topic map alone
        # cannot preserve interleaving or the cursor of an emptied topic.
        cursors = self._ingest_cursors if ingest_cursors is None else ingest_cursors
        ingested = self._ingest_events if ingest_events is None else ingest_events
        if floor or len(payload) > 1 or cursors or ingested:
            payload[""] = {
                "floor": dict(floor),
                "order": [e.topic for e in log],
            }
            if cursors or ingested:
                payload[""]["ingest"] = {
                    "cursors": {key: dict(value) for key, value in cursors.items()},
                    "events": {key: dict(value) for key, value in ingested.items()},
                }
        setter = getattr(self.backend, "set", None)
        if setter is None:
            raise EventError("backend has no set(key, value)")
        setter(BACKEND_KEY, payload)

    # -- internal ---------------------------------------------------------

    def _index(self, event: EventEnvelope) -> None:
        self._events.setdefault(event.topic, []).append(event)
        self._log.append(event)
        self._by_id[event.event_id] = event
        self._last[event.topic] = event.sequence

    def _enforce_capacity(self) -> None:
        while len(self._log) > self.capacity:
            event = self._log.pop(0)
            self._events[event.topic].pop(0)
            self._floor[event.topic] = event.sequence
            self._by_id.pop(event.event_id)
            self._ingest_events.pop(event.event_id, None)
            self.dropped += 1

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
    ) -> EventEnvelope:
        if not topic:
            raise EventError("topic must be a non-empty string")
        if not type:
            raise EventError("type must be a non-empty string")
        if not agent_id:
            raise EventError("agent_id must be a non-empty string")

        if event_id and event_id in self._by_id:
            return self._by_id[event_id]

        event = make_event(
            topic, type, source_node, agent_id, payload,
            sequence=self._last.get(topic, 0) + 1,
            event_id=event_id,
            device_id=device_id,
            task_id=task_id,
            step_id=step_id,
            causation_id=causation_id,
        )
        # Publish to readers and the idempotency index only after commit.
        if self.backend is not None:
            floor = self._floor.copy()
            if len(self._log) == self.capacity:
                oldest = self._log[0]
                floor[oldest.topic] = oldest.sequence
                retained = self._log[1:]
            else:
                retained = self._log
            self._persist([*retained, event], floor)
        self._index(event)
        self._enforce_capacity()
        return event

    def ingest(self, event: EventEnvelope, device_id: str) -> EventIngestResult:
        """Persist one device event and advance its source cursor.

        The source cursor and the event record are written in the same backend
        value. A retry with the same event ID is idempotent. A future sequence
        is rejected with :class:`ReplayGap` until the missing history arrives.
        """
        if not isinstance(event, EventEnvelope):
            raise EventError("event must be an EventEnvelope")
        event.validate()
        if not isinstance(device_id, str) or not device_id:
            raise EventError("device_id must be a non-empty string")
        if event.device_id not in (None, device_id):
            raise EventError("event device_id does not match ingest device")
        if type(event.sequence) is not int or event.sequence < 1:
            raise EventError("ingested event sequence must be >= 1")

        record = self._ingest_events.get(event.event_id)
        if record is not None:
            if ((record["device_id"], record["topic"], record["source_sequence"])
                    != (device_id, event.topic, event.sequence)):
                raise EventError("event_id was already ingested with different identity")
            return EventIngestResult(
                self._by_id.get(event.event_id), event.sequence,
                record["local_sequence"],
                self._ingest_cursors.get(device_id, {}).get(event.topic, event.sequence),
                duplicate=True,
            )

        if event.event_id in self._by_id:
            raise EventError("event_id already exists outside the ingest cursor")
        current = self._ingest_cursors.get(device_id, {}).get(event.topic, 0)
        if event.sequence <= current:
            return EventIngestResult(None, event.sequence, 0, current, duplicate=True)
        if event.sequence != current + 1:
            raise ReplayGap(event.topic, current + 1, event.sequence, current)

        stored = make_event(
            event.topic, event.type, event.source_node, event.agent_id,
            event.payload, sequence=self._last.get(event.topic, 0) + 1,
            event_id=event.event_id, device_id=event.device_id,
            task_id=event.task_id, step_id=event.step_id,
            causation_id=event.causation_id, timestamp_ns=event.timestamp_ns,
        )
        floor = self._floor.copy()
        retained = self._log
        if len(self._log) == self.capacity:
            oldest = self._log[0]
            floor[oldest.topic] = oldest.sequence
            retained = self._log[1:]
        log = [*retained, stored]
        cursors = {key: dict(value) for key, value in self._ingest_cursors.items()}
        cursors.setdefault(device_id, {})[event.topic] = event.sequence
        ingested = {key: dict(value) for key, value in self._ingest_events.items()}
        ingested[event.event_id] = {
            "device_id": device_id,
            "topic": event.topic,
            "source_sequence": event.sequence,
            "local_sequence": stored.sequence,
        }
        self._persist(log, floor, cursors, ingested)
        self._index(stored)
        self._ingest_cursors = cursors
        self._ingest_events = ingested
        self._enforce_capacity()
        return EventIngestResult(stored, event.sequence, stored.sequence, event.sequence)

    # -- read -------------------------------------------------------------

    def iter_after(self, after_seq: int = 0, *, topic: Optional[str] = None,
                   agent_id: Optional[str] = None) -> Iterator[EventEnvelope]:
        """Yield matching events in log order, applying the cursor per topic."""
        source = self._log if topic is None else self._events.get(topic, [])
        for event in source:
            if event.sequence > after_seq and (agent_id is None or event.agent_id == agent_id):
                yield event

    def read(
        self,
        topic: Optional[str] = None,
        after_seq: int = 0,
        limit: int = 100,
        agent_id: Optional[str] = None,
    ) -> List[EventEnvelope]:
        if limit <= 0:
            return []
        # A dense topic lets paginated readers jump straight to the requested
        # window. A global read can mix sequence numbers from different topics.
        if topic is not None and agent_id is None:
            source = self._events.get(topic, [])
            if source and source[-1].sequence - source[0].sequence + 1 == len(source):
                start = max(0, after_seq + 1 - source[0].sequence)
                return source[start:start + limit]
        return list(islice(self.iter_after(after_seq, topic=topic, agent_id=agent_id), limit))

    def replay(self, topic: str, handler: Callable[[EventEnvelope], None], after_seq: int = 0) -> int:
        if handler is None:
            raise EventError("handler is required")
        # Snapshot before invoking handlers, which may append to this topic.
        events = self.read(topic, after_seq=after_seq, limit=self.count(topic))
        for event in events:
            handler(event)
        return len(events)

    def last_seq(self, topic: Optional[str] = None) -> int:
        if topic is not None:
            return self._last.get(topic, 0)
        return max(self._last.values()) if self._last else 0

    def verify(self, topic: Optional[str] = None) -> bool:
        topics = [topic] if topic is not None else sorted(self._events)
        for name in topics:
            events = self._events.get(name, [])
            floor = self._floor.get(name, 0)
            if self._last.get(name, 0) != floor + len(events):
                return False
            for seq, event in enumerate(events, start=floor + 1):
                if (event.sequence != seq or event.topic != name
                        or self._by_id.get(event.event_id) is not event):
                    return False
        return True

    def by_id(self, event_id: str) -> Optional[EventEnvelope]:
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
        count = 0
        for event in bucket:
            if event.sequence > upto_seq:
                break
            count += 1
        if not count:
            return 0
        log = [e for e in self._log if e.topic != topic or e.sequence > upto_seq]
        floor = dict(self._floor)
        floor[topic] = bucket[count - 1].sequence
        self._persist(log, floor)
        for event in bucket[:count]:
            self._by_id.pop(event.event_id)
        del bucket[:count]
        self._floor = floor
        self._log = log
        return count
