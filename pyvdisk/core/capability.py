"""Capability registry for the Agent Core.

A capability is what one device body can *do*. It is described by a frozen
:class:`CapabilitySpec` (name, version, effect tags, risk, schemas) and bound to
a device by a :class:`CapabilityRecord`. The :class:`CapabilityRegistry` is the
single lookup surface the planner and the request router use: enumerate, match by
free-text query, check health and validate an input payload before it leaves the
Core.

Everything is stdlib-only. Persistence is a single backend key holding
``{device_id: {name: spec_dict}}`` so a restart sees exactly what was committed.
"""
from __future__ import annotations

import copy
import re
import time
from dataclasses import dataclass, field, fields, replace
from typing import Any, Dict, List, Optional, Tuple

from .schema import validate

__all__ = [
    "CAPABILITY_STORAGE_KEY",
    "HEALTH_STATES",
    "RISK_LEVELS",
    "CapabilityError",
    "CapabilitySpec",
    "CapabilityRecord",
    "CapabilityRegistry",
    "parse_capability_name",
    "capability_matches",
]

#: Fixed persistence key. The value is ``{device_id: {name: spec_dict}}``.
CAPABILITY_STORAGE_KEY = "__capabilities__"

HEALTH_STATES = ("healthy", "degraded", "offline")
RISK_LEVELS = ("low", "medium", "high")

_NAME_CHARS = re.compile(r"^[a-z0-9_.\-]+$")
_VERSION_CHARS = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.+\-]*$")
_TOKEN_SPLIT = re.compile(r"[.\s/:_\-]+")


class CapabilityError(RuntimeError):
    """A capability definition, lookup or payload violates the registry contract."""


def _now_ns() -> int:
    return time.time_ns()


# --- names -------------------------------------------------------------------


def parse_capability_name(name: str) -> Tuple[str, str, str]:
    """Split ``"browser.page.read"`` into ``("browser", "page", "read")``.

    A valid name is lowercase, uses only ``[a-z0-9_.-]``, has no empty segment
    and carries at least two dot-separated segments. Longer names keep the tail
    joined in the third slot; two-segment names get an empty third slot.
    """
    if not isinstance(name, str):
        raise CapabilityError("capability name must be a string, got {0}".format(
            type(name).__name__))
    if name.strip() != name or name == "":
        raise CapabilityError("capability name must be non-empty without padding whitespace")
    if not _NAME_CHARS.match(name):
        raise CapabilityError(
            "capability name {0!r} may only contain [a-z0-9_.-]".format(name))
    segments = name.split(".")
    if len(segments) < 2:
        raise CapabilityError(
            "capability name {0!r} must have at least two segments (domain.action)".format(name))
    for segment in segments:
        if segment == "":
            raise CapabilityError(
                "capability name {0!r} has an empty segment".format(name))
    if len(segments) == 2:
        return segments[0], segments[1], ""
    if len(segments) == 3:
        return segments[0], segments[1], segments[2]
    return segments[0], segments[1], ".".join(segments[2:])


def _tokens(text: str) -> List[str]:
    return [t for t in _TOKEN_SPLIT.split(text.strip().lower()) if t]


def capability_matches(spec: "CapabilitySpec", query: str) -> float:
    """Return a 0..1 relevance score for ``query`` against ``spec``.

    Bands (highest first): exact / whole-segment substring ``1.0``; every query
    token present in name+description+tags ``0.8``; query is a prefix of a name
    segment ``0.5``; otherwise the fraction of query tokens matched scaled into
    ``(0, 0.5)``; no hit ``0.0``.
    """
    if not isinstance(query, str):
        return 0.0
    q = query.strip().lower()
    if not q:
        return 0.0
    name = spec.name.lower()
    if q == name or name.startswith(q + ".") or name.endswith("." + q) or ("." + q + ".") in name:
        return 1.0
    tokens = _tokens(q)
    if not tokens:
        return 0.0
    haystack = set(_tokens(name))
    haystack.update(_tokens(spec.description.lower()))
    for tag in spec.tags:
        haystack.update(_tokens(tag.lower()))
    matched = [t for t in tokens if t in haystack]
    if len(matched) == len(tokens):
        return 0.8
    if any(segment.startswith(q) for segment in name.split(".")):
        return 0.5
    if matched:
        return 0.5 * (float(len(matched)) / float(len(tokens)))
    return 0.0


# --- spec --------------------------------------------------------------------


def _as_tuple(value: Any, name: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for item in value:
            if not isinstance(item, str):
                raise CapabilityError("{0} entries must be strings, got {1!r}".format(name, item))
            out.append(item)
        return tuple(out)
    raise CapabilityError("{0} must be a tuple/list of strings, got {1}".format(
        name, type(value).__name__))


@dataclass(frozen=True)
class CapabilitySpec:
    """Immutable description of one capability a device body can provide."""

    name: str
    version: str = "1.0.0"
    description: str = ""
    input_schema: Dict[str, Any] = field(default_factory=dict)
    output_schema: Dict[str, Any] = field(default_factory=dict)
    effects: Tuple[str, ...] = ()
    idempotent: bool = True
    risk: str = "low"
    timeout_ms: Optional[int] = None
    device_id: Optional[str] = None
    tags: Tuple[str, ...] = ()

    # -- serialization ------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "input_schema": copy.deepcopy(dict(self.input_schema)),
            "output_schema": copy.deepcopy(dict(self.output_schema)),
            "effects": list(self.effects),
            "idempotent": bool(self.idempotent),
            "risk": self.risk,
            "timeout_ms": self.timeout_ms,
            "device_id": self.device_id,
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CapabilitySpec":
        if not isinstance(data, dict):
            raise CapabilityError("CapabilitySpec payload must be a mapping, got {0}".format(
                type(data).__name__))
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise CapabilityError("CapabilitySpec got unknown fields: {0}".format(
                ", ".join(sorted(unknown))))
        payload = dict(data)
        payload["effects"] = _as_tuple(payload.get("effects", ()), "effects")
        payload["tags"] = _as_tuple(payload.get("tags", ()), "tags")
        for key in ("input_schema", "output_schema"):
            value = payload.get(key, {})
            if value is None:
                payload[key] = {}
            elif not isinstance(value, dict):
                raise CapabilityError("{0} must be a mapping".format(key))
            else:
                payload[key] = copy.deepcopy(value)
        return cls(**payload)

    # -- checks -------------------------------------------------------------

    def validate(self) -> "CapabilitySpec":
        parse_capability_name(self.name)
        if not isinstance(self.version, str) or not _VERSION_CHARS.match(self.version):
            raise CapabilityError(
                "version {0!r} must look like a version string (e.g. 1.0.0)".format(self.version))
        if not isinstance(self.description, str):
            raise CapabilityError("description must be a string")
        if self.risk not in RISK_LEVELS:
            raise CapabilityError("risk must be one of {0}, got {1!r}".format(
                ", ".join(RISK_LEVELS), self.risk))
        if not isinstance(self.idempotent, bool):
            raise CapabilityError("idempotent must be a bool")
        if self.timeout_ms is not None:
            if not isinstance(self.timeout_ms, int) or isinstance(self.timeout_ms, bool):
                raise CapabilityError("timeout_ms must be an int or None")
            if self.timeout_ms <= 0:
                raise CapabilityError("timeout_ms must be > 0, got {0}".format(self.timeout_ms))
        if self.device_id is not None:
            if not isinstance(self.device_id, str) or self.device_id.strip() == "":
                raise CapabilityError("device_id must be a non-empty string or None")
        for label, values in (("effects", self.effects), ("tags", self.tags)):
            if not isinstance(values, tuple):
                raise CapabilityError("{0} must be a tuple of strings".format(label))
            for item in values:
                if not isinstance(item, str) or item.strip() == "":
                    raise CapabilityError("{0} entries must be non-empty strings".format(label))
        if not isinstance(self.input_schema, dict):
            raise CapabilityError("input_schema must be a mapping")
        if not isinstance(self.output_schema, dict):
            raise CapabilityError("output_schema must be a mapping")
        return self

    def with_device(self, device_id: str) -> "CapabilitySpec":
        """Bind this spec to ``device_id`` (returns a new frozen instance)."""
        return replace(self, device_id=device_id)


# --- record ------------------------------------------------------------------


@dataclass
class CapabilityRecord:
    """One capability as instantiated on one device body."""

    spec: CapabilitySpec
    device_id: str
    registered_at_ns: int
    health: str = "healthy"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spec": self.spec.to_dict(),
            "device_id": self.device_id,
            "registered_at_ns": self.registered_at_ns,
            "health": self.health,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CapabilityRecord":
        if not isinstance(data, dict):
            raise CapabilityError("CapabilityRecord payload must be a mapping")
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise CapabilityError("CapabilityRecord got unknown fields: {0}".format(
                ", ".join(sorted(unknown))))
        spec = data.get("spec")
        if isinstance(spec, dict):
            spec = CapabilitySpec.from_dict(spec)
        if not isinstance(spec, CapabilitySpec):
            raise CapabilityError("CapabilityRecord.spec must be a CapabilitySpec or mapping")
        record = cls(
            spec=spec,
            device_id=data.get("device_id", spec.device_id or ""),
            registered_at_ns=int(data.get("registered_at_ns", 0)),
            health=data.get("health", "healthy"),
        )
        if not isinstance(record.device_id, str) or record.device_id.strip() == "":
            raise CapabilityError("CapabilityRecord.device_id must be a non-empty string")
        if record.health not in HEALTH_STATES:
            raise CapabilityError("health must be one of {0}, got {1!r}".format(
                ", ".join(HEALTH_STATES), record.health))
        return record

    def copy(self) -> "CapabilityRecord":
        return CapabilityRecord.from_dict(self.to_dict())


# --- registry ----------------------------------------------------------------


class _DictBackend:
    """Minimal in-process backend used when the caller passes ``None``."""

    def __init__(self) -> None:
        self._data: Dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value


class CapabilityRegistry:
    """Device-bound capability index with search, health and input validation."""

    def __init__(self, backend=None) -> None:
        self._backend = backend if backend is not None else _DictBackend()
        self._records: Dict[str, Dict[str, CapabilityRecord]] = {}
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self) -> None:
        raw = self._backend.get(CAPABILITY_STORAGE_KEY)
        if not raw:
            self._records = {}
            return
        if not isinstance(raw, dict):
            raise CapabilityError(
                "backend value at {0!r} must be a dict, got {1}".format(
                    CAPABILITY_STORAGE_KEY, type(raw).__name__))
        records: Dict[str, Dict[str, CapabilityRecord]] = {}
        for device_id, specs in raw.items():
            if not isinstance(device_id, str) or device_id.strip() == "":
                raise CapabilityError("stored device id must be a non-empty string")
            if not isinstance(specs, dict):
                raise CapabilityError("stored capabilities for {0!r} must be a mapping".format(device_id))
            per_device: Dict[str, CapabilityRecord] = {}
            for name, payload in specs.items():
                if isinstance(payload, dict) and "spec" in payload and "device_id" in payload:
                    record = CapabilityRecord.from_dict(payload)
                else:
                    spec = CapabilitySpec.from_dict(payload)
                    record = CapabilityRecord(
                        spec=spec.with_device(device_id),
                        device_id=device_id,
                        registered_at_ns=0,
                        health="healthy",
                    )
                if record.spec.name != name:
                    raise CapabilityError(
                        "stored capability name mismatch: key {0!r}, payload {1!r}".format(
                            name, record.spec.name))
                per_device[name] = record
            records[device_id] = per_device
        self._records = records

    def _persist(self) -> None:
        payload: Dict[str, Dict[str, Any]] = {}
        for device_id, per_device in self._records.items():
            payload[device_id] = {name: record.spec.to_dict()
                                  for name, record in per_device.items()}
        self._backend.set(CAPABILITY_STORAGE_KEY, payload)

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _check_device_id(device_id: str) -> str:
        if not isinstance(device_id, str) or device_id.strip() == "":
            raise CapabilityError("device_id must be a non-empty string")
        return device_id

    @staticmethod
    def _check_health(health: str) -> str:
        if health not in HEALTH_STATES:
            raise CapabilityError("health must be one of {0}, got {1!r}".format(
                ", ".join(HEALTH_STATES), health))
        return health

    def _all(self) -> List[CapabilityRecord]:
        return [record for per_device in self._records.values()
                for record in per_device.values()]

    def _require(self, name: str, device_id: Optional[str]) -> CapabilityRecord:
        record = self.get(name, device_id)
        if record is None:
            raise CapabilityError("unknown capability {0!r} on device {1!r}".format(
                name, device_id if device_id is not None else "<any>"))
        return record

    # -- write paths ---------------------------------------------------------

    def register(self, spec: CapabilitySpec, device_id: str) -> CapabilityRecord:
        """Add or replace one capability on one device.

        Re-registering an existing ``(name, device_id)`` updates the spec and
        health-independent fields but keeps the original ``registered_at_ns``.
        """
        if isinstance(spec, dict):
            spec = CapabilitySpec.from_dict(spec)
        if not isinstance(spec, CapabilitySpec):
            raise CapabilityError("spec must be a CapabilitySpec, got {0}".format(
                type(spec).__name__))
        spec.validate()
        self._check_device_id(device_id)
        bound = spec.with_device(device_id)
        per_device = self._records.setdefault(device_id, {})
        existing = per_device.get(bound.name)
        record = CapabilityRecord(
            spec=bound,
            device_id=device_id,
            registered_at_ns=existing.registered_at_ns if existing else _now_ns(),
            health=existing.health if existing else "healthy",
        )
        per_device[bound.name] = record
        self._persist()
        return record

    def unregister(self, name: str, device_id: str) -> bool:
        self._check_device_id(device_id)
        per_device = self._records.get(device_id)
        if not per_device or name not in per_device:
            return False
        del per_device[name]
        if not per_device:
            del self._records[device_id]
        self._persist()
        return True

    def set_health(self, name: str, device_id: str, health: str) -> CapabilityRecord:
        self._check_health(health)
        record = self._require(name, device_id)
        updated = record.copy()
        updated.health = health
        self._records[record.device_id][name] = updated
        self._persist()
        return updated

    # -- read paths ----------------------------------------------------------

    def get(self, name: str, device_id: Optional[str] = None) -> Optional[CapabilityRecord]:
        """Fetch one record.

        With ``device_id`` the lookup is exact. Without it the first device in
        sorted order that advertises ``name`` wins (deterministic across runs).
        """
        if device_id is not None:
            per_device = self._records.get(device_id)
            if not per_device:
                return None
            return per_device.get(name)
        for candidate in sorted(self._records):
            record = self._records[candidate].get(name)
            if record is not None:
                return record
        return None

    def list(self, prefix: str = "", device_id: Optional[str] = None,
             health: Optional[str] = None) -> List[CapabilityRecord]:
        """Enumerate records filtered by name prefix, device and health."""
        if health is not None:
            self._check_health(health)
        out: List[CapabilityRecord] = []
        for record in self._all():
            if prefix and not record.spec.name.startswith(prefix):
                continue
            if device_id is not None and record.device_id != device_id:
                continue
            if health is not None and record.health != health:
                continue
            out.append(record)
        out.sort(key=lambda r: (r.spec.name, r.device_id))
        return out

    def search(self, query: str, device_id: Optional[str] = None,
               limit: int = 10, min_score: float = 0.1) -> List[CapabilityRecord]:
        """Rank records by :func:`capability_matches` (descending score)."""
        if limit is not None and limit < 0:
            raise CapabilityError("limit must be >= 0")
        scored: List[Tuple[float, str, str, CapabilityRecord]] = []
        for record in self._all():
            if device_id is not None and record.device_id != device_id:
                continue
            score = capability_matches(record.spec, query)
            if score <= 0.0 or score < min_score:
                continue
            scored.append((score, record.spec.name, record.device_id, record))
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        result = [item[3] for item in scored]
        if limit is None:
            return result
        return result[:limit]

    def validate_input(self, name: str, payload: Dict[str, Any],
                       device_id: Optional[str] = None) -> List[str]:
        """Validate ``payload`` against the capability's ``input_schema``.

        Returns ``[]`` when the payload is acceptable, otherwise a list of
        human-readable violations (empty schema accepts any object payload).
        """
        record = self._require(name, device_id)
        if not isinstance(payload, dict):
            return ["$: expected object, got {0}".format(type(payload).__name__)]
        schema = record.spec.input_schema
        if not schema:
            return []
        return validate(payload, schema)

    def devices_for(self, name: str) -> List[str]:
        """Sorted device ids that advertise ``name``."""
        return sorted(device_id for device_id, per_device in self._records.items()
                      if name in per_device)

    def stats(self) -> Dict[str, Any]:
        records = self._all()
        health_counts = {state: 0 for state in HEALTH_STATES}
        for record in records:
            health_counts[record.health] = health_counts.get(record.health, 0) + 1
        return {
            "total": len(records),
            "devices": len(self._records),
            "health_counts": health_counts,
        }
