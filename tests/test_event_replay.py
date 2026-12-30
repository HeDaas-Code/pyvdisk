"""Event bus contract: sequencing, idempotency, replay, persistence."""
import pytest

from pyvdisk.core.events import EventBus, EventError, SequenceViolation
from pyvdisk.protocol.envelopes import EventEnvelope


class MemoryBackend:
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value


# --- append / read -----------------------------------------------------------


def test_invalid_backend_setter_does_not_publish_event():
    backend = MemoryBackend()
    backend.set = False
    bus = EventBus(backend)
    with pytest.raises(EventError, match="backend has no set"):
        bus.append("task", "task.created", "node-1", "agent-1")
    assert bus.count("task") == 0
    assert bus.last_seq("task") == 0


def test_append_returns_envelope_and_read_roundtrip():
    b = EventBus()
    event = b.append("task", "task.created", "node-1", "agent-1", {"goal": "build"})
    payload = event.to_dict()
    assert payload["event_id"]
    assert payload["sequence"] == 1
    assert payload["topic"] == "task"
    assert payload["type"] == "task.created"
    assert payload["source_node"] == "node-1"
    assert payload["agent_id"] == "agent-1"
    assert payload["payload"] == {"goal": "build"}

    items = b.read("task")
    assert [e.sequence for e in items] == [1]
    assert items[0].event_id == payload["event_id"]


def test_sequence_monotonic_per_topic():
    b = EventBus()
    for index in range(5):
        b.append("task", "task.step", "node-1", "agent-1", {"i": index})
    assert [e.sequence for e in b.read("task")] == [1, 2, 3, 4, 5]
    assert b.last_seq("task") == 5


def test_duplicate_event_id_is_idempotent():
    b = EventBus()
    first = b.append("task", "task.created", "node-1", "agent-1", {"n": 1}, event_id="evt-fixed")
    again = b.append("task", "task.created", "node-1", "agent-1", {"n": 2}, event_id="evt-fixed")
    assert first.event_id == again.event_id
    assert again.sequence == 1
    assert again.payload == {"n": 1}
    assert b.count("task") == 1
    assert b.last_seq("task") == 1
    assert b.by_id("evt-fixed").sequence == 1


def test_topics_are_numbered_independently():
    b = EventBus()
    b.append("task", "task.created", "n", "a")
    b.append("task", "task.created", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    assert [e.sequence for e in b.read("task")] == [1, 2]
    assert [e.sequence for e in b.read("memory")] == [1, 2, 3]
    assert b.last_seq("task") == 2
    assert b.last_seq("memory") == 3
    assert b.last_seq() == 3
    assert b.count() == 5


def test_after_seq_and_limit():
    b = EventBus()
    for _ in range(6):
        b.append("task", "task.tick", "n", "a")
    assert [e.sequence for e in b.read("task", after_seq=2)] == [3, 4, 5, 6]
    assert [e.sequence for e in b.read("task", after_seq=2, limit=2)] == [3, 4]
    assert [e.sequence for e in b.read("task", after_seq=6)] == []
    assert b.read("task", limit=0) == []


def test_pagination_after_eviction_and_across_topics():
    b = EventBus(capacity=4)
    for topic in ("task", "task", "memory", "task", "memory", "task"):
        b.append(topic, "tick", "n", "a")
    assert [e.sequence for e in b.read("task", after_seq=1, limit=1)] == [3]
    assert [e.sequence for e in b.read("task", after_seq=3)] == [4]
    assert [(e.topic, e.sequence) for e in b.read(after_seq=1, limit=2)] == [
        ("task", 3), ("memory", 2),
    ]
    assert b.verify()


def test_read_uses_actual_sequences_if_an_old_log_has_gaps():
    backend = MemoryBackend()
    b = EventBus(backend)
    for _ in range(4):
        b.append("task", "tick", "n", "a")
    del backend.data["__events__"]["task"][1]
    restored = EventBus(backend)
    assert not restored.verify()
    assert [e.sequence for e in restored.read("task", after_seq=2)] == [3, 4]


def test_agent_id_filter_is_exact():
    b = EventBus()
    b.append("task", "task.tick", "n", "agent-1", {"k": 1})
    b.append("task", "task.tick", "n", "agent-10", {"k": 2})
    b.append("task", "task.tick", "n", "agent-2", {"k": 3})
    only = b.read("task", agent_id="agent-1")
    assert len(only) == 1
    assert only[0].payload == {"k": 1}
    assert [e.agent_id for e in b.read("task", agent_id="agent-2")] == ["agent-2"]


# --- replay ------------------------------------------------------------------


def test_replay_calls_handler_in_order_and_returns_count():
    b = EventBus()
    for index in range(4):
        b.append("task", "task.tick", "n", "a", {"i": index})
    seen = []
    handled = b.replay("task", lambda event: seen.append(event.sequence))
    assert handled == 4
    assert seen == [1, 2, 3, 4]

    tail = []
    handled = b.replay("task", lambda event: tail.append(event.sequence), after_seq=2)
    assert handled == 2
    assert tail == [3, 4]
    assert b.replay("unknown-topic", lambda event: None) == 0


def test_replay_only_visits_events_present_before_handler_appends():
    b = EventBus()
    b.append("task", "tick", "n", "a")

    def respond(event):
        if event.type == "tick":
            b.append("task", "ack", "n", "a", causation_id=event.event_id)

    assert b.replay("task", respond) == 1
    tick, ack = b.read("task")
    assert ack.causation_id == tick.event_id


# --- verify ------------------------------------------------------------------


def test_verify_true_for_healthy_topics():
    b = EventBus()
    for _ in range(3):
        b.append("task", "task.tick", "n", "a")
    b.append("memory", "memory.written", "n", "a")
    assert b.verify() is True
    assert b.verify("task") is True
    assert b.verify("memory") is True


def test_verify_false_when_gap_injected():
    b = EventBus()
    for _ in range(4):
        b.append("task", "task.tick", "n", "a")
    assert b.verify("task") is True
    del b._events["task"][1]  # drop sequence 2 -> 1,3,4
    assert b.verify("task") is False
    assert b.verify() is False


def test_verify_false_when_duplicate_injected():
    b = EventBus()
    for _ in range(3):
        b.append("task", "task.tick", "n", "a")
    b._events["task"][1] = b._events["task"][0]  # 1,1,3
    assert b.verify("task") is False


# --- truncate ----------------------------------------------------------------


def test_truncate_updates_last_seq_and_count():
    b = EventBus()
    for _ in range(5):
        b.append("task", "task.tick", "n", "a")
    removed = b.truncate("task", 2)
    assert removed == 2
    assert b.count("task") == 3
    assert b.last_seq("task") == 5
    assert [e.sequence for e in b.read("task")] == [3, 4, 5]
    assert b.verify("task") is True
    # truncating below the remaining window is a no-op
    assert b.truncate("task", 1) == 0
    assert b.count("task") == 3
    # a later append keeps climbing from the old high-water mark
    b.append("task", "task.tick", "n", "a")
    assert b.last_seq("task") == 6


# --- capacity ----------------------------------------------------------------


def test_capacity_evicts_oldest_and_counts_dropped():
    b = EventBus(capacity=3)
    for index in range(5):
        b.append("task", "task.tick", "n", "a", {"i": index})
    assert b.dropped == 2
    assert b.count() == 3
    assert [e.sequence for e in b.read("task")] == [3, 4, 5]
    assert b.last_seq("task") == 5
    assert b.verify("task") is True


def test_capacity_eviction_spans_topics_in_append_order():
    b = EventBus(capacity=2)
    a1 = b.append("task", "task.tick", "n", "a")
    m1 = b.append("memory", "memory.written", "n", "a")
    m2 = b.append("memory", "memory.written", "n", "a")
    assert b.dropped == 1
    assert b.by_id(a1.event_id) is None
    assert b.by_id(m1.event_id) is not None
    assert b.by_id(m2.event_id) is not None
    assert b.count() == 2
    assert b.verify() is True


# --- persistence -------------------------------------------------------------


def test_backend_persists_and_reloads():
    backend = MemoryBackend()
    b = EventBus(backend=backend)
    b.append("task", "task.created", "n", "a", {"goal": "g"}, task_id="task-1")
    b.append("memory", "memory.written", "n", "a", {"fact": "f"})
    raw = backend.get("__events__")
    assert set(raw) == {"", "task", "memory"}
    assert raw[""]["order"] == ["task", "memory"]
    assert raw["task"][0]["sequence"] == 1

    restored = EventBus(backend=backend)
    assert restored.count() == 2
    assert restored.last_seq("task") == 1
    assert restored.read("task")[0].payload == {"goal": "g"}
    assert restored.verify() is True
    # sequence keeps climbing after reload instead of restarting
    nxt = restored.append("task", "task.created", "n", "a")
    assert nxt.sequence == 2
    assert backend.get("__events__")["task"][1]["sequence"] == 2


# --- errors ------------------------------------------------------------------


@pytest.mark.parametrize("invalid", [
    {"unexpected": True}, {"payload": []}, {"topic": "another"}, {"sequence": 0},
])
def test_restore_rejects_corrupt_records_instead_of_dropping_fields(invalid):
    backend = MemoryBackend()
    event = EventBus(backend).append("task", "task.created", "n", "a")
    assert isinstance(event, EventEnvelope)
    backend.data["__events__"]["task"][0].update(invalid)
    with pytest.raises(EventError, match="task"):
        EventBus(backend)


def test_backend_read_failure_is_not_an_empty_log():
    class Unreadable(MemoryBackend):
        def get(self, key):
            raise OSError("unreadable log")

    with pytest.raises(OSError, match="unreadable log"):
        EventBus(Unreadable())


def test_append_rejects_blank_identity_fields():
    b = EventBus()
    with pytest.raises(EventError):
        b.append("", "task.tick", "n", "a")
    with pytest.raises(EventError):
        b.append("task", "", "n", "a")
    with pytest.raises(EventError):
        b.append("task", "task.tick", "n", "")
    assert issubclass(SequenceViolation, EventError)


def test_commit_failure_does_not_publish_or_evict_and_same_id_can_retry():
    class Backend(MemoryBackend):
        broken = False

        def set(self, key, value):
            if self.broken:
                raise OSError("disk full")
            super().set(key, value)

    backend = Backend()
    bus = EventBus(backend, capacity=1)
    first = bus.append("a", "tick", "n", "a")
    backend.broken = True
    with pytest.raises(OSError):
        bus.append("b", "tick", "n", "a", event_id="retry")
    with pytest.raises(OSError):
        bus.truncate("a", 1)
    assert bus.read() == [first] and bus.verify() and bus.dropped == 0
    assert bus.by_id("retry") is None and bus.last_seq("b") == 0
    backend.broken = False
    second = bus.append("b", "tick", "n", "a", event_id="retry")
    reopened = EventBus(backend)
    assert reopened.read() == [second] and reopened.last_seq("a") == 1
    assert reopened.append("a", "tick", "n", "a").sequence == 2


def test_reload_order_empty_topic_and_legacy_map():
    backend = MemoryBackend()
    bus = EventBus(backend)
    for topic in ("b", "a", "b", "a"):
        bus.append(topic, "tick", "n", "a")
    assert EventBus(backend).read() == bus.read()
    bus.truncate("b", 2)
    restored = EventBus(backend)
    assert restored.verify() and restored.last_seq("b") == 2
    assert restored.append("b", "tick", "n", "a").sequence == 3
    backend.data["__events__"] = {"a": backend.data["__events__"]["a"]}
    assert EventBus(backend).verify()


def test_pull_subscriptions_are_independent_and_detect_lost_history():
    from pyvdisk.agent import AgentCore, AgentCoreError
    from pyvdisk.agent_backends import InMemoryBackend

    backend = InMemoryBackend()
    with AgentCore.open(backend=backend) as core:
        a = core.events.subscribe("jobs")
        b = core.events.subscribe("jobs")
        assert a.poll() == []
        first = core.events.append("jobs", "start")
        core.events.append("elsewhere", "start")
        second = core.events.append("jobs", "end")
        assert a.poll(1) == [first]
        assert b.poll() == [first, second]
        assert core.events.topics() == ["elsewhere", "jobs"]
    with pytest.raises(AgentCoreError):
        a.poll()
    with AgentCore.open(backend=backend) as core:
        assert core.events.subscribe("jobs", after_seq=a.cursor).poll() == [second]
        core._events.truncate("jobs", 2)
        with pytest.raises(SequenceViolation):
            core.events.subscribe("jobs").poll()


def test_checkpoint_store_does_not_keep_failed_writes(tmp_path, monkeypatch):
    from pyvdisk.infrastructure.checkpoint import CheckpointStore

    store = CheckpointStore.from_host(tmp_path / "state.json")
    store.set("existing", 1)
    def fail():
        raise OSError("disk full")
    monkeypatch.setattr(store, "save", fail)
    for key in ("existing", "new"):
        with pytest.raises(OSError):
            store.set(key, 2)
    assert store.get("existing") == 1 and store.get("new") is None
