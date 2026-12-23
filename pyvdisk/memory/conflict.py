"""Conflict detection and resolution for shared memory.

A memory record states ``(subject, predicate, object)``. Two records that share
``subject`` and ``predicate`` but disagree on ``object`` are a conflict: the
agent cannot both live in Shanghai and in Beijing at the same time. Records that
differ only in wording are not conflicts -- they are duplicates, and the store
deduplicates by ``(subject, predicate, object)`` key.

Only *active* records take part: a record that was expired or superseded is
already history and must never veto a new observation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from ..core.records import MemoryRecord

#: Conflict reasons.
REASON_DIFFERENT_OBJECT = "different_object"
REASON_STALE_VERSION = "stale_version"
REASON_EXPIRED_OVERLAP = "expired_overlap"

#: Predicates that legitimately hold several objects at once. "user prefers A"
#: and "user prefers B" are both true, so they must not supersede each other;
#: only functional relations ("user is in Shanghai") contest a single object.
MULTI_VALUED_PREDICATES = frozenset({
    "prefers", "knows", "owns", "works_on", "related_to", "learned",
})

RESOLVE_POLICIES = ("newest_wins", "highest_confidence", "coexist", "manual")

#: Outcomes returned by :func:`resolve`.
ACCEPT = "accept"
REJECT = "reject"
COEXIST = "coexist"


@dataclass(frozen=True)
class Conflict:
    """One active record that disagrees with a candidate on the object slot."""

    key: str
    candidate_id: str
    existing_id: str
    reason: str          # different_object | stale_version | expired_overlap
    existing_object: str
    candidate_object: str


def memory_key(subject: str, predicate: str, object_: str) -> str:
    """Full identity of a memory statement."""
    return "{0}|{1}|{2}".format(subject, predicate, object_)


def relation_key(record: MemoryRecord) -> str:
    """The contested relation: two records with this key cannot both hold."""
    return "{0}|{1}".format(record.subject, record.predicate)


def detect(candidate: MemoryRecord, existing: List[MemoryRecord]) -> List[Conflict]:
    """Return every active record that conflicts with ``candidate``.

    A record conflicts when it has the same ``subject`` and ``predicate`` but a
    different ``object``, is still active, and is not the candidate itself. The
    result is ordered by ``valid_from_ns`` so the caller can reason about which
    observation is newer.
    """
    conflicts: List[Conflict] = []
    if candidate.predicate in MULTI_VALUED_PREDICATES:
        # Non-functional relation: every object is an independent fact.
        return conflicts
    candidate_relation = relation_key(candidate)
    for record in existing:
        if record.memory_id == candidate.memory_id:
            continue
        if not record.active:
            continue
        if relation_key(record) != candidate_relation:
            continue
        if record.object == candidate.object:
            continue
        reason = (
            REASON_STALE_VERSION
            if candidate.valid_from_ns < record.valid_from_ns
            else REASON_DIFFERENT_OBJECT
        )
        conflicts.append(
            Conflict(
                key=memory_key(record.subject, record.predicate, record.object),
                candidate_id=candidate.memory_id,
                existing_id=record.memory_id,
                reason=reason,
                existing_object=record.object,
                candidate_object=candidate.object,
            )
        )
    return conflicts


def _beats(candidate: MemoryRecord, conflict: Conflict, existing_by_id: Dict[str, MemoryRecord],
           policy: str) -> bool:
    existing = existing_by_id.get(conflict.existing_id)
    if existing is None:
        # The caller dropped the record; nothing left to contradict.
        return True
    if policy == "newest_wins":
        return candidate.valid_from_ns > existing.valid_from_ns
    if policy == "highest_confidence":
        return float(candidate.confidence) > float(existing.confidence)
    return False


def resolve(candidate: MemoryRecord, conflicts: List[Conflict],
            existing_by_id: Dict[str, MemoryRecord],
            policy: str = "newest_wins") -> str:
    """Decide what to do with ``candidate`` against ``conflicts``.

    Returns ``"accept"`` (the candidate replaces every conflicting record),
    ``"reject"`` (at least one conflict outranks it) or ``"coexist"`` (both
    statements stay, e.g. under the ``coexist`` / ``manual`` policies).
    """
    if policy not in RESOLVE_POLICIES:
        raise ValueError(
            "unknown resolve policy {0!r}; expected one of {1}".format(
                policy, ", ".join(RESOLVE_POLICIES)))
    if not conflicts:
        return ACCEPT
    if policy in ("coexist", "manual"):
        return COEXIST
    for conflict in conflicts:
        if not _beats(candidate, conflict, existing_by_id, policy):
            return REJECT
    return ACCEPT


__all__ = [
    "Conflict",
    "RESOLVE_POLICIES",
    "REASON_DIFFERENT_OBJECT",
    "REASON_STALE_VERSION",
    "REASON_EXPIRED_OVERLAP",
    "ACCEPT",
    "REJECT",
    "COEXIST",
    "memory_key",
    "relation_key",
    "detect",
    "resolve",
]
