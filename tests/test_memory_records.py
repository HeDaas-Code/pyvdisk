"""Shared memory store + conflict resolution."""
from __future__ import annotations

import pytest

from pyvdisk.core.records import MemoryRecord
from pyvdisk.memory.conflict import (
    Conflict,
    detect,
    memory_key,
    relation_key,
    resolve,
)
from pyvdisk.memory.store import MemoryError, MemoryStore

T0 = 1_700_000_000_000_000_000


class FakeBackend:
    """In-memory stand-in for a key/value persistence backend."""

    def __init__(self) -> None:
        self.data = {}
        self.writes = 0

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.writes += 1
        self.data[key] = value


def make_record(object_="上海", predicate="located_at", subject="agent.a",
                content=None, valid_from_ns=None, confidence=1.0,
                memory_id=None, agent_id="agent.a", type_="semantic",
                version=1):
    kwargs = dict(
        agent_id=agent_id,
        type=type_,
        subject=subject,
        predicate=predicate,
        object=object_,
        content=content if content is not None else "{0} {1} {2}".format(
            subject, predicate, object_),
        valid_from_ns=valid_from_ns if valid_from_ns is not None else T0,
        confidence=confidence,
        version=version,
    )
    if memory_id is not None:
        kwargs["memory_id"] = memory_id
    record = MemoryRecord(**kwargs)
    record.validate()
    return record


# -- persistence -------------------------------------------------------------


def test_write_read_and_reload_from_backend():
    backend = FakeBackend()
    store = MemoryStore(backend=backend)
    record = make_record()

    assert store.propose(record).status == "accepted"
    assert store.get(record.memory_id) is None, "propose must not write"

    stored = store.commit(record)
    assert stored.memory_id == record.memory_id
    assert store.get(record.memory_id).content == record.content
    assert "memory_id" in backend.data["__memory__"][record.memory_id]

    reloaded = MemoryStore(backend=backend)
    again = reloaded.get(record.memory_id)
    assert again is not None
    assert again.to_dict() == stored.to_dict()
    assert [r.memory_id for r in reloaded.list()] == [record.memory_id]


# -- conflict policies -------------------------------------------------------


def test_newest_wins_accepts_and_supersedes_old_record():
    store = MemoryStore(policy="newest_wins")
    old = make_record(object_="上海", valid_from_ns=T0)
    store.commit(old)

    new = make_record(object_="北京", valid_from_ns=T0 + 10)
    proposal = store.propose(new)
    assert proposal.status == "superseded"
    assert proposal.superseded_ids == [old.memory_id]
    assert proposal.conflicts[0].reason == "different_object"

    store.commit(new)

    old_now = store.get(old.memory_id)
    new_now = store.get(new.memory_id)
    assert old_now.active is False
    assert old_now.superseded_by == new.memory_id
    assert old_now.valid_to_ns is not None
    assert old_now.version == old.version + 1
    assert new_now.supersedes == old.memory_id
    assert [r.memory_id for r in store.list()] == [new.memory_id]


def test_newest_wins_rejects_older_candidate():
    store = MemoryStore(policy="newest_wins")
    newer = make_record(object_="北京", valid_from_ns=T0 + 10)
    store.commit(newer)
    older = make_record(object_="上海", valid_from_ns=T0)

    proposal = store.propose(older)
    assert proposal.status == "rejected"
    assert proposal.conflicts[0].reason == "stale_version"

    with pytest.raises(MemoryError):
        store.commit(older)
    assert store.get(older.memory_id) is None
    assert store.get(newer.memory_id).active is True


def test_highest_confidence_rejects_low_confidence():
    store = MemoryStore(policy="highest_confidence")
    confident = make_record(object_="上海", confidence=0.9, valid_from_ns=T0)
    store.commit(confident)

    weaker = make_record(object_="北京", confidence=0.4, valid_from_ns=T0 + 10)
    assert store.propose(weaker).status == "rejected"
    with pytest.raises(MemoryError):
        store.commit(weaker)

    stronger = make_record(object_="北京", confidence=0.95, valid_from_ns=T0 + 20)
    assert store.propose(stronger).status == "superseded"
    store.commit(stronger)
    assert store.get(confident.memory_id).active is False
    assert [r.memory_id for r in store.list()] == [stronger.memory_id]
    # equal confidence is not strictly higher -> rejected
    tie = make_record(object_="广州", confidence=0.95, valid_from_ns=T0 + 30)
    assert store.propose(tie).status == "rejected"


def test_coexist_keeps_both_records():
    store = MemoryStore(policy="coexist")
    first = make_record(object_="上海", valid_from_ns=T0)
    second = make_record(object_="北京", valid_from_ns=T0 + 10)

    store.commit(first)
    assert store.propose(second).status == "coexisted"
    store.commit(second)

    ids = {r.memory_id for r in store.list()}
    assert ids == {first.memory_id, second.memory_id}
    assert store.get(first.memory_id).active is True
    assert store.get(second.memory_id).supersedes is None


# -- invariants --------------------------------------------------------------


def test_version_rollback_is_rejected():
    backend = FakeBackend()
    store = MemoryStore(backend=backend)
    v1 = make_record(memory_id="mem-rollback", version=1)
    store.commit(v1)

    v2 = make_record(memory_id="mem-rollback", version=2, content="agent.a located_at 北京")
    store.commit(v2)
    assert store.get("mem-rollback").version == 2

    with pytest.raises(MemoryError):
        store.commit(make_record(memory_id="mem-rollback", version=1))
    assert store.get("mem-rollback").version == 2

    # a re-read from the backend keeps the monotonic state
    assert MemoryStore(backend=backend).get("mem-rollback").version == 2


def test_expire_marks_record_inactive():
    store = MemoryStore()
    record = make_record()
    store.commit(record)

    expired = store.expire(record.memory_id, now_ns=T0 + 100)
    assert expired.valid_to_ns == T0 + 100
    assert expired.active is False
    assert expired.version == record.version + 1

    assert store.get(record.memory_id).active is False
    assert store.list() == []
    assert [r.memory_id for r in store.list(active_only=False)] == [record.memory_id]
    assert store.stats()["expired"] == 1
    assert store.stats()["active"] == 0


def test_history_is_ordered_and_includes_superseded():
    store = MemoryStore(policy="newest_wins")
    first = make_record(object_="上海", valid_from_ns=T0)
    second = make_record(object_="北京", valid_from_ns=T0 + 10)
    third = make_record(object_="广州", valid_from_ns=T0 + 20)
    store.commit(first)
    store.commit(second)
    store.commit(third)

    rows = store.history("agent.a", "located_at")
    assert [r.object for r in rows] == ["上海", "北京", "广州"]
    assert [r.valid_from_ns for r in rows] == sorted(r.valid_from_ns for r in rows)
    assert rows[0].superseded_by is not None
    assert rows[-1].active is True
    assert store.history("agent.a", "prefers") == []


def test_explicit_supersede_links_versions():
    store = MemoryStore()
    old = make_record(object_="上海")
    store.commit(old)

    replacement = make_record(object_="深圳")
    stored = store.supersede(old.memory_id, replacement)

    assert stored.supersedes == old.memory_id
    assert stored.version == old.version + 1
    closed = store.get(old.memory_id)
    assert closed.superseded_by == stored.memory_id
    assert closed.valid_to_ns is not None
    with pytest.raises(MemoryError):
        store.supersede(old.memory_id, make_record(object_="广州"))


# -- recall ------------------------------------------------------------------


def test_recall_keyword_hits_limit_and_reverse_chronological_default():
    store = MemoryStore(policy="coexist")
    a = make_record(object_="Python", content="writes Python services", valid_from_ns=T0)
    b = make_record(object_="Rust", content="reads python bindings", valid_from_ns=T0 + 10)
    c = make_record(object_="Go", content="compiles fast binaries", valid_from_ns=T0 + 20)
    for record in (a, b, c):
        store.commit(record)

    hits = store.recall("agent.a", query="python")
    assert {r.memory_id for r in hits} == {a.memory_id, b.memory_id}

    one = store.recall("agent.a", query="python", limit=1)
    assert len(one) == 1 and one[0].memory_id == a.memory_id  # content+object = 2 hits

    empty = store.recall("agent.a", query="", limit=2)
    assert [r.memory_id for r in empty] == [c.memory_id, b.memory_id]

    assert store.recall("agent.other", query="python") == []
    assert store.recall("agent.a", query="python", type_="episodic") == []


# -- stats / policies --------------------------------------------------------


def test_stats_counts_are_correct():
    store = MemoryStore(policy="coexist")
    store.commit(make_record(object_="上海", type_="semantic"))
    store.commit(make_record(object_="北京", type_="preference", predicate="prefers"))
    store.commit(make_record(object_="Rust", type_="preference", predicate="prefers"))
    store.commit(make_record(subject="agent.b", object_="笔记", agent_id="agent.b"))

    stats = store.stats(agent_id="agent.a")
    assert stats["total"] == 3
    assert stats["active"] == 3
    assert stats["superseded"] == 0
    assert stats["expired"] == 0
    assert stats["by_type"] == {"semantic": 1, "preference": 2}
    assert stats["by_predicate"] == {"located_at": 1, "prefers": 2}
    assert stats["agents"] == ["agent.a"]
    assert stats["policy"] == "coexist"

    assert store.stats()["total"] == 4
    assert len(store.list(agent_id="agent.a")) == 3
    assert len(store.list(type_="preference")) == 2


def test_unknown_policy_raises_value_error():
    with pytest.raises(ValueError):
        MemoryStore(policy="bogus_policy")

    candidate = make_record(object_="北京")
    existing = make_record(object_="上海")
    conflicts = detect(candidate, [existing])
    assert len(conflicts) == 1
    with pytest.raises(ValueError):
        resolve(candidate, conflicts, {existing.memory_id: existing}, policy="bogus_policy")
    assert resolve(candidate, [], {}) == "accept"


def test_conflict_key_helpers_and_detect_filters():
    existing = make_record(object_="上海", valid_from_ns=T0 + 5)
    candidate = make_record(object_="北京", valid_from_ns=T0 + 10)

    assert memory_key("agent.a", "located_at", "上海") == "agent.a|located_at|上海"
    assert relation_key(existing) == "agent.a|located_at"

    conflicts = detect(candidate, [existing])
    assert conflicts == [Conflict(
        key="agent.a|located_at|上海",
        candidate_id=candidate.memory_id,
        existing_id=existing.memory_id,
        reason="different_object",
        existing_object="上海",
        candidate_object="北京",
    )]

    # same object -> duplicate, not a conflict
    assert detect(make_record(object_="上海", valid_from_ns=T0 + 11), [existing]) == []
    # different predicate -> different relation
    assert detect(make_record(object_="北京", predicate="travel_to"), [existing]) == []
    # inactive records never conflict
    expired = store_inactive(existing)
    assert detect(candidate, [expired]) == []
    # a record never conflicts with itself
    assert detect(candidate, [candidate]) == []


def store_inactive(record):
    closed = record.copy()
    closed.valid_to_ns = closed.valid_from_ns + 1
    return closed.validate()
