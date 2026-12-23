"""Durable shared memory for the Agent Core.

The store is deliberately small and dependency-free. It keeps the authoritative
in-memory index of :class:`MemoryRecord` objects and mirrors it into a pluggable
backend under one fixed key, so a restart (or a second process sharing the same
backend) sees exactly the records that were committed.

Write model:

* :meth:`MemoryStore.propose` never mutates anything -- it only reports what
  *would* happen, together with the conflicts that were found.
* :meth:`MemoryStore.commit` is the only path that writes a new record. If the
  configured policy rejects the candidate it raises :class:`MemoryError` and the
  store is left untouched.
* :meth:`MemoryStore.supersede` is the explicit replacement path: the old record
  is closed (``superseded_by`` + ``valid_to_ns`` + ``version + 1``) and the new
  one points back at it via ``supersedes``.

Monotonicity: an existing ``memory_id`` can never be rolled back to a smaller
``version``. That is the one invariant that makes the store safe under retries.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..core.records import MemoryRecord
from .conflict import Conflict, resolve, ACCEPT, COEXIST, REJECT, detect

#: Fixed persistence key. The value is ``{memory_id: record.to_dict()}``.
STORAGE_KEY = "__memory__"


class MemoryError(RuntimeError):
    """Raised when a memory write violates the store contract."""


class _DictBackend:
    """Minimal in-process backend used when the caller passes ``None``."""

    def __init__(self) -> None:
        self._data: Dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self._data.get(key)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value


@dataclass
class ProposalResult:
    """Outcome of a dry-run :meth:`MemoryStore.propose`."""

    status: str                       # accepted | rejected | coexisted | superseded
    record: MemoryRecord
    conflicts: List[Conflict] = field(default_factory=list)
    superseded_ids: List[str] = field(default_factory=list)


def _now_ns() -> int:
    return time.time_ns()


class MemoryStore:
    """Versioned, policy-driven memory store shared by every agent body."""

    def __init__(self, backend=None, policy: str = "newest_wins") -> None:
        if policy not in ("newest_wins", "highest_confidence", "coexist", "manual"):
            raise ValueError(
                "unknown memory policy {0!r}; expected newest_wins, "
                "highest_confidence, coexist or manual".format(policy))
        self.policy = policy
        self._backend = backend if backend is not None else _DictBackend()
        self._records: Dict[str, MemoryRecord] = {}
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self) -> None:
        raw = self._backend.get(STORAGE_KEY)
        if not raw:
            self._records = {}
            return
        if not isinstance(raw, dict):
            raise MemoryError(
                "backend value at {0!r} must be a dict, got {1}".format(
                    STORAGE_KEY, type(raw).__name__))
        records: Dict[str, MemoryRecord] = {}
        for memory_id, payload in raw.items():
            if not isinstance(payload, dict):
                raise MemoryError("stored memory {0} is not a mapping".format(memory_id))
            record = MemoryRecord.from_dict(payload)
            if record.memory_id != memory_id:
                raise MemoryError(
                    "stored memory id mismatch: key {0}, payload {1}".format(
                        memory_id, record.memory_id))
            records[memory_id] = record
        self._records = records

    def _persist(self) -> None:
        self._backend.set(
            STORAGE_KEY,
            {memory_id: record.to_dict() for memory_id, record in self._records.items()},
        )

    # -- helpers -------------------------------------------------------------

    def _active_records(self) -> List[MemoryRecord]:
        return [r for r in self._records.values() if r.active]

    def _conflicts_for(self, record: MemoryRecord) -> List[Conflict]:
        existing = sorted(self._records.values(), key=lambda r: (r.valid_from_ns, r.memory_id))
        return detect(record, existing)

    def _check_monotonic(self, record: MemoryRecord) -> None:
        current = self._records.get(record.memory_id)
        if current is not None and record.version < current.version:
            raise MemoryError(
                "memory {0} cannot move from version {1} back to {2}".format(
                    record.memory_id, current.version, record.version))

    def _decision(self, record: MemoryRecord) -> tuple:
        conflicts = self._conflicts_for(record)
        decision = resolve(record, conflicts, self._records, self.policy)
        return decision, conflicts

    def _close(self, record: MemoryRecord, superseded_by: str, now: int) -> MemoryRecord:
        closed = record.copy()
        closed.superseded_by = superseded_by
        closed.valid_to_ns = max(now, closed.valid_from_ns)
        closed.version = record.version + 1
        closed.updated_at_ns = now
        return closed.validate()

    # -- write paths ---------------------------------------------------------

    def propose(self, record: MemoryRecord) -> ProposalResult:
        """Report the outcome of committing ``record`` without writing anything."""
        record.validate()
        decision, conflicts = self._decision(record)
        if decision == REJECT:
            return ProposalResult("rejected", record, conflicts, [])
        if decision == COEXIST:
            return ProposalResult("coexisted", record, conflicts, [])
        if conflicts:
            return ProposalResult(
                "superseded", record, conflicts, [c.existing_id for c in conflicts])
        return ProposalResult("accepted", record, conflicts, [])

    def commit(self, record: MemoryRecord) -> MemoryRecord:
        """Persist ``record``, applying the configured conflict policy."""
        record.validate()
        self._check_monotonic(record)
        decision, conflicts = self._decision(record)
        if decision == REJECT:
            raise MemoryError(
                "memory {0} rejected by policy {1} against {2}".format(
                    record.memory_id, self.policy,
                    ", ".join(c.existing_id for c in conflicts)))
        stored = record.copy()
        now = _now_ns()
        if decision == ACCEPT and conflicts:
            superseded_ids = [c.existing_id for c in conflicts]
            for existing_id in superseded_ids:
                existing = self._records[existing_id]
                self._records[existing_id] = self._close(existing, stored.memory_id, now)
            if stored.supersedes is None:
                newest = max(
                    (self._records[i] for i in superseded_ids),
                    key=lambda r: (r.valid_from_ns, r.memory_id),
                )
                stored.supersedes = newest.memory_id
        stored.updated_at_ns = now
        self._records[stored.memory_id] = stored
        self._persist()
        return stored.copy()

    def supersede(self, old_id: str, new_record: MemoryRecord) -> MemoryRecord:
        """Close ``old_id`` and insert ``new_record`` as its replacement."""
        old = self._records.get(old_id)
        if old is None:
            raise MemoryError("unknown memory {0}".format(old_id))
        if old.superseded_by is not None:
            raise MemoryError("memory {0} was already superseded by {1}".format(
                old_id, old.superseded_by))
        new_record.validate()
        self._check_monotonic(new_record)
        if new_record.memory_id in self._records:
            raise MemoryError(
                "supersede needs a fresh memory_id; {0} already exists".format(
                    new_record.memory_id))
        now = _now_ns()
        replacement = new_record.copy()
        replacement.supersedes = old_id
        replacement.version = old.version + 1
        replacement.updated_at_ns = now
        replacement.validate()
        self._records[old_id] = self._close(old, replacement.memory_id, now)
        self._records[replacement.memory_id] = replacement
        self._persist()
        return replacement.copy()

    def expire(self, memory_id: str, now_ns: Optional[int] = None) -> MemoryRecord:
        """Close a record's validity window without inventing a replacement."""
        record = self._records.get(memory_id)
        if record is None:
            raise MemoryError("unknown memory {0}".format(memory_id))
        now = _now_ns() if now_ns is None else int(now_ns)
        expired = record.copy()
        expired.valid_to_ns = max(now, record.valid_from_ns)
        expired.version = record.version + 1
        expired.updated_at_ns = now
        expired.validate()
        self._records[memory_id] = expired
        self._persist()
        return expired.copy()

    # -- read paths ----------------------------------------------------------

    def get(self, memory_id: str) -> Optional[MemoryRecord]:
        record = self._records.get(memory_id)
        return record.copy() if record is not None else None

    def list(self, agent_id: Optional[str] = None, type_: Optional[str] = None,
             active_only: bool = True) -> List[MemoryRecord]:
        rows = [
            record for record in self._records.values()
            if (agent_id is None or record.agent_id == agent_id)
            and (type_ is None or record.type == type_)
            and (record.active if active_only else True)
        ]
        rows.sort(key=lambda r: (r.valid_from_ns, r.memory_id), reverse=True)
        return [r.copy() for r in rows]

    def recall(self, agent_id: str, query: str = "", limit: int = 10,
               type_: Optional[str] = None) -> List[MemoryRecord]:
        """Keyword recall over one agent's active memories, best hits first."""
        if limit <= 0:
            return []
        candidates = self.list(agent_id=agent_id, type_=type_, active_only=True)
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return candidates[:limit]
        scored = []
        for record in candidates:
            haystack = " ".join((record.content, record.subject, record.object)).lower()
            score = 0
            for term in terms:
                if term in haystack:
                    score += haystack.count(term)
            if score:
                scored.append((score, record))
        scored.sort(key=lambda item: (item[0], item[1].valid_from_ns, item[1].memory_id),
                    reverse=True)
        return [record for _, record in scored[:limit]]

    def history(self, subject: str, predicate: str) -> List[MemoryRecord]:
        """Every version ever stored for one relation, oldest first."""
        rows = [
            record for record in self._records.values()
            if record.subject == subject and record.predicate == predicate
        ]
        rows.sort(key=lambda r: (r.valid_from_ns, r.version, r.memory_id))
        return [r.copy() for r in rows]

    def stats(self, agent_id: Optional[str] = None) -> Dict[str, Any]:
        rows = [r for r in self._records.values()
                if agent_id is None or r.agent_id == agent_id]
        by_type: Dict[str, int] = {}
        by_predicate: Dict[str, int] = {}
        for record in rows:
            by_type[record.type] = by_type.get(record.type, 0) + 1
            by_predicate[record.predicate] = by_predicate.get(record.predicate, 0) + 1
        active = sum(1 for r in rows if r.active)
        superseded = sum(1 for r in rows if r.superseded_by is not None)
        expired = sum(1 for r in rows if r.superseded_by is None and r.valid_to_ns is not None)
        return {
            "agent_id": agent_id,
            "total": len(rows),
            "active": active,
            "superseded": superseded,
            "expired": expired,
            "by_type": by_type,
            "by_predicate": by_predicate,
            "agents": sorted({r.agent_id for r in rows}),
            "policy": self.policy,
        }


__all__ = ["MemoryError", "ProposalResult", "MemoryStore", "STORAGE_KEY"]
