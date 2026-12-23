"""Event bus contract: sequencing, idempotency, replay, persistence."""
import pytest

from pyvdisk.core.events import EventBus, EventError, SequenceViolation


# --- helpers -----------------------------------------------------------------


def as_dict(event):
    """Normalise an EventEnvelope instance or the dict fallback to a plain dict."""
    if isinstance(event, dict):
        return dict(event)
    to_dict = getattr(event, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    return {
        name: getattr(event, name)
        for name in (
            "event_id", "sequence", "topic", "type", "source_node", "agent_id",
            "device_id", "task_id", "step_id", "causation_id", "timestamp_ns",
            "payload", "schema_version",
        )
    }


def seq_of(event):
    return as_dict(event)["sequence"]


class MemoryBackend:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value


def bus(**kwargs):
    return EventBus(**kwargs)


# --- append / read -----------------------------------------------------------


def test_append_returns_envelope_and_read_roundtrip():
    b = bus()
    event = b.append("task", "task.created", "node-1", "agent-1", {"goal": "build"})
    payload = as_dict(event)
    assert payload["event_id"]
    assert payload["sequence"] == 1
    assert payload["topic"] == "task"
    assert payload["type"] == "task.created"
    assert payload["source_node"] == "node-1"
    assert payload["agent_id"] == "agent-1"
    assert payload["payload"] == {"goal": "build"}

    items = b.read("task")
    assert [as_dict(e)["sequence"] for e in items] == [1]
    assert as_dict(items[0])["event_id"] == payload["event_id"]


def test_sequence_monotonic_per_topic():
    b = bus()
    for index in range(5):
        b.append("task", "task.step", "node-1", "agent-1", {"i": index})
    assert [seq_of(e) for e in b.read("task")] == [1, 2, 3, 4, 5]
    assert b.last_seq("task") == 5


def test_duplicate_event_id_is_idempotent():
    b = bus()
    first = b.append("task", "task.created", "node-1", "agent-1", {"n": 1}, event_id="evt-fixed")
    again = b.append("task", "task.created", "node-1", "agent-1", {"n": 2}, event_id="evt-fixed")
    assert as_dict(first)["event_id"] == as_dict(again)["event_id"]
    assert as_dict(again)["sequence"] == 1
    assert as_dict(again)["payload"] == {"n": 1}
    assert b.count("task") == 1
    assert b.last_seq("task") == 1
    assert as_dict(b.by_id("evt-fixed"))["sequence"] == 1


def test_topics_are_numbered_independently():
    b = bus()
    b.append("task", "task.created", "n", "a")
    b.append("task", "task.created", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    assert [seq_of(e) for e in b.read("task")] == [1, 2]
    assert [seq_of(e) for e in b.read("memory")] == [1, 2, 3]
    assert b.last_seq("task") == 2
    assert b.last_seq("memory") == 3
    assert b.last_seq() == 3
    assert b.count() == 5


def test_after_seq_and_limit():
    b = bus()
    for _ in range(6):
        b.append("task", "task.tick", "n", "a")
    assert [seq_of(e) for e in b.read("task", after_seq=2)] == [3, 4, 5, 6]
    assert [seq_of(e) for e in b.read("task", after_seq=2, limit=2)] == [3, 4]
    assert [seq_of(e) for e in b.read("task", after_seq=6)] == []
    assert b.read("task", limit=0) == []


def test_agent_id_filter_is_exact():
    b = bus()
    b.append("task", "task.tick", "n", "agent-1", {"k": 1})
    b.append("task", "task.tick", "n", "agent-10", {"k": 2})
    b.append("task", "task.tick", "n", "agent-2", {"k": 3})
    only = b.read("task", agent_id="agent-1")
    assert len(only) == 1
    assert as_dict(only[0])["payload"] == {"k": 1}
    assert [as_dict(e)["agent_id"] for e in b.read("task", agent_id="agent-2")] == ["agent-2"]


# --- replay ------------------------------------------------------------------


def test_replay_calls_handler_in_order_and_returns_count():
    b = bus()
    for index in range(4):
        b.append("task", "task.tick", "n", "a", {"i": index})
    seen = []
    handled = b.replay("task", lambda event: seen.append(seq_of(event)))
    assert handled == 4
    assert seen == [1, 2, 3, 4]

    tail = []
    handled = b.replay("task", lambda event: tail.append(seq_of(event)), after_seq=2)
    assert handled == 2
    assert tail == [3, 4]
    assert b.replay("unknown-topic", lambda event: None) == 0


# --- verify ------------------------------------------------------------------


def test_verify_true_for_healthy_topics():
    b = bus()
    for _ in range(3):
        b.append("task", "task.tick", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    assert b.verify() is True
    assert b.verify("task") is True
    assert b.verify("memory") is True


def test_verify_false_when_gap_injected():
    b = bus()
    for _ in range(4):
        b.append("task", "task.tick", "n", "a")
    assert b.verify("task") is True
    del b._events["task"][1]  # drop sequence 2 -> 1,3,4
    assert b.verify("task") is False
    assert b.verify() is False


def test_verify_false_when_duplicate_injected():
    b = bus()
    for _ in range(3):
        b.append("task", "task.tick", "n", "a")
    b._events["task"][1] = b._events["task"][0]  # 1,1,3
    assert b.verify("task") is False


# --- truncate ----------------------------------------------------------------


def test_truncate_updates_last_seq_and_count():
    b = bus()
    for _ in range(5):
        b.append("task", "task.tick", "n", "a")
    removed = b.truncate("task", 2)
    assert removed == 2
    assert b.count("task") == 3
    assert b.last_seq("task") == 5
    assert [seq_of(e) for e in b.read("task")] == [3, 4, 5]
    assert b.verify("task") is True
    # truncating below the remaining window is a no-op
    assert b.truncate("task", 1) == 0
    assert b.count("task") == 3
    # a later append keeps climbing from the old high-water mark
    b.append("task", "task.tick", "n", "a")
    assert b.last_seq("task") == 6


# --- capacity ----------------------------------------------------------------


def test_capacity_evicts_oldest_and_counts_dropped():
    b = bus(capacity=3)
    for index in range(5):
        b.append("task", "task.tick", "n", "a", {"i": index})
    assert b.dropped == 2
    assert b.count() == 3
    assert [seq_of(e) for e in b.read("task")] == [3, 4, 5]
    assert b.last_seq("task") == 5
    assert b.verify("task") is True


def test_capacity_eviction_spans_topics_in_append_order():
    b = bus(capacity=2)
    a1 = b.append("task", "task.tick", "n", "a")
    m1 = b.append("memory", "memory.written", "n", "a")
    m2 = b.append("memory", "memory.written", "n", "a")
    assert b.dropped == 1
    assert b.by_id(as_dict(a1)["event_id"]) is None
    assert b.by_id(as_dict(m1)["event_id"]) is not None
    assert b.by_id(as_dict(m2)["event_id"]) is not None
    assert b.count() == 2
    assert b.verify() is True


# --- persistence -------------------------------------------------------------


def test_backend_persists_and_reloads(tmp_path):
    backend = MemoryBackend()
    b = EventBus(backend=backend)
    b.append("task", "task.created", "n", "a", {"goal": "g"}, task_id="task-1")
    b.append("memory", "memory.written", "n", "a", {"fact": "f"})
    raw = backend.get("__events__")
    assert set(raw) == {"task", "memory"}
    assert raw["task"][0]["sequence"] == 1

    restored = EventBus(backend=backend)
    assert restored.count() == 2
    assert restored.last_seq("task") == 1
    assert as_dict(restored.read("task")[0])["payload"] == {"goal": "g"}
    assert restored.verify() is True
    # sequence keeps climbing after reload instead of restarting
    nxt = restored.append("task", "task.created", "n", "a")
    assert as_dict(nxt)["sequence"] == 2
    assert backend.get("__events__")["task"][1]["sequence"] == 2


# --- errors ------------------------------------------------------------------


def test_append_rejects_blank_identity_fields():
    b = bus()
    with pytest.raises(EventError):
        b.append("", "task.tick", "n", "a")
    with pytest.raises(EventError):
        b.append("task", "", "n", "a")
    with pytest.raises(EventError):
        b.append("task", "task.tick", "n", "")
    assert issubclass(SequenceViolation, EventError)
