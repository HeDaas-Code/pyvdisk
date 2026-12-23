"""Online message envelopes for the Agent Core wire protocol.

Three families travel the wire between Core, devices and the runtime:

* :class:`EventEnvelope`   - an immutable fact that already happened.
* :class:`RequestEnvelope` - a bounded ask: capability + input + deadline.
* :class:`ResponseEnvelope` - the settled outcome of exactly one request.

Plus the action triad (:class:`ActionGoal`, :class:`ActionFeedback`,
:class:`ActionResult`) used by long-running device actions.

Every envelope validates against the matching schema in
:mod:`pyvdisk.core.schema` through ``validate_named``; a violation raises
:class:`EnvelopeError` carrying the first three violations. Wire form is compact
canonical JSON (sorted keys, no spaces) so that hashes are reproducible across
nodes and languages.
"""
from __future__ import annotations

import json
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field, fields as dataclass_fields
from typing import Any, Dict, List, Optional

from ..core.records import SCHEMA_VERSION, new_id
from ..core.schema import validate_named

__all__ = [
    "EnvelopeError",
    "EventEnvelope",
    "RequestEnvelope",
    "ResponseEnvelope",
    "ActionGoal",
    "ActionFeedback",
    "ActionResult",
    "DedupeWindow",
    "make_event",
    "make_request",
    "next_sequence",
    "RESPONSE_STATUSES",
    "ACTION_RESULT_STATUSES",
]

#: Legal values for :attr:`ResponseEnvelope.status`.
RESPONSE_STATUSES = ("completed", "failed", "cancelled", "rejected")

#: Legal values for :attr:`ActionResult.status`.
ACTION_RESULT_STATUSES = ("succeeded", "failed", "cancelled")

#: How many violations an :class:`EnvelopeError` quotes before truncating.
_ERROR_HEAD = 3

class EnvelopeError(ValueError):
    """Raised when an envelope cannot satisfy its own wire contract."""


# --- shared helpers ----------------------------------------------------------


def _now_ns() -> int:
    return time.time_ns()


def _drop_none(data: Dict[str, Any]) -> Dict[str, Any]:
    """Absent optional fields are omitted, never serialized as JSON null."""
    return {key: value for key, value in data.items() if value is not None}


def _format_errors(kind: str, errors: List[str]) -> str:
    head = errors[:_ERROR_HEAD]
    suffix = "" if len(errors) <= _ERROR_HEAD else " (+{0} more)".format(len(errors) - _ERROR_HEAD)
    return "{0} invalid: {1}{2}".format(kind, "; ".join(head), suffix)


def _raise_if_invalid(kind: str, schema_name: str, data: Dict[str, Any]) -> None:
    errors = validate_named(schema_name, data)
    if errors:
        raise EnvelopeError(_format_errors(kind, errors))


def _coerce_mapping(kind: str, data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise EnvelopeError(
            "{0} must be a mapping, got {1}".format(kind, type(data).__name__)
        )
    return data


def _reject_unknown(kind: str, cls: Any, data: Dict[str, Any]) -> None:
    known = {f.name for f in dataclass_fields(cls)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise EnvelopeError(
            "{0} got unknown fields: {1}".format(kind, ", ".join(unknown))
        )


def _check_dict_field(kind: str, name: str, value: Any) -> None:
    if not isinstance(value, dict):
        raise EnvelopeError(
            "{0}.{1} must be an object, got {2}".format(kind, name, type(value).__name__)
        )


def _check_list_of_dicts(kind: str, name: str, value: Any) -> None:
    if not isinstance(value, list):
        raise EnvelopeError(
            "{0}.{1} must be a list, got {2}".format(kind, name, type(value).__name__)
        )
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise EnvelopeError(
                "{0}.{1}[{2}] must be an object, got {3}".format(
                    kind, name, index, type(item).__name__
                )
            )


def _check_list_of_str(kind: str, name: str, value: Any) -> None:
    if not isinstance(value, list):
        raise EnvelopeError(
            "{0}.{1} must be a list, got {2}".format(kind, name, type(value).__name__)
        )
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise EnvelopeError(
                "{0}.{1}[{2}] must be a string, got {3}".format(
                    kind, name, index, type(item).__name__
                )
            )


def _dump_canonical(data: Dict[str, Any]) -> bytes:
    return json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _load_canonical(kind: str, data: Any) -> Dict[str, Any]:
    if isinstance(data, (bytes, bytearray)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise EnvelopeError("{0} wire payload is not valid UTF-8: {1}".format(kind, exc))
    elif isinstance(data, str):
        text = data
    else:
        raise EnvelopeError(
            "{0} wire payload must be bytes or str, got {1}".format(
                kind, type(data).__name__
            )
        )
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise EnvelopeError("{0} wire payload is not JSON: {1}".format(kind, exc))
    if not isinstance(parsed, dict):
        raise EnvelopeError(
            "{0} wire payload must be a JSON object, got {1}".format(
                kind, type(parsed).__name__
            )
        )
    return parsed


def _base_dict(obj: Any) -> Dict[str, Any]:
    return _drop_none(asdict(obj))


# --- event -------------------------------------------------------------------


@dataclass
class EventEnvelope:
    """A fact that happened, at a total order position on its source node.

    Events are append-only. ``sequence`` is dense and monotonic per
    ``source_node``; ``causation_id`` points at the event that caused this one so
    a reader can rebuild the causal chain without a second index.
    """

    event_id: str = ""
    sequence: int = 0
    topic: str = ""
    type: str = ""
    source_node: str = ""
    agent_id: str = ""
    device_id: Optional[str] = None
    task_id: Optional[str] = None
    step_id: Optional[str] = None
    causation_id: Optional[str] = None
    timestamp_ns: int = field(default_factory=_now_ns)
    payload: Dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    # -- serialization --------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return _base_dict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EventEnvelope":
        data = _coerce_mapping(cls.__name__, data)
        _reject_unknown(cls.__name__, cls, data)
        return cls(**data).validate()

    def wire(self) -> bytes:
        return _dump_canonical(self.to_dict())

    @classmethod
    def unwire(cls, data: bytes) -> "EventEnvelope":
        return cls.from_dict(_load_canonical(cls.__name__, data))

    # -- contract -------------------------------------------------------------

    def validate(self) -> "EventEnvelope":
        data = self.to_dict()
        _raise_if_invalid(type(self).__name__, "event_envelope", data)
        if not isinstance(self.sequence, int) or isinstance(self.sequence, bool):
            raise EnvelopeError("EventEnvelope.sequence must be an integer")
        if self.sequence < 0:
            raise EnvelopeError("EventEnvelope.sequence must be >= 0, got {0}".format(self.sequence))
        _check_dict_field("EventEnvelope", "payload", self.payload)
        return self


# --- request -----------------------------------------------------------------


@dataclass
class RequestEnvelope:
    """One capability invocation, bounded by a deadline and shaped by context.

    ``context_version`` pins the Core state the caller reasoned against, so the
    receiving device can refuse a stale plan; ``idempotency_key`` lets a retry be
    collapsed at the device instead of executed twice.
    """

    request_id: str = ""
    capability: str = ""
    agent_id: str = ""
    device_id: Optional[str] = None
    task_id: Optional[str] = None
    step_id: Optional[str] = None
    run_id: Optional[str] = None
    input: Dict[str, Any] = field(default_factory=dict)
    context_version: int = 0
    deadline_ns: Optional[int] = None
    idempotency_key: Optional[str] = None
    schema_version: int = SCHEMA_VERSION

    # -- serialization --------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return _base_dict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RequestEnvelope":
        data = _coerce_mapping(cls.__name__, data)
        _reject_unknown(cls.__name__, cls, data)
        return cls(**data).validate()

    def wire(self) -> bytes:
        return _dump_canonical(self.to_dict())

    @classmethod
    def unwire(cls, data: bytes) -> "RequestEnvelope":
        return cls.from_dict(_load_canonical(cls.__name__, data))

    # -- contract -------------------------------------------------------------

    def validate(self) -> "RequestEnvelope":
        data = self.to_dict()
        _raise_if_invalid(type(self).__name__, "request_envelope", data)
        _check_dict_field("RequestEnvelope", "input", self.input)
        if not isinstance(self.context_version, int) or isinstance(self.context_version, bool):
            raise EnvelopeError("RequestEnvelope.context_version must be an integer")
        if self.context_version < 0:
            raise EnvelopeError(
                "RequestEnvelope.context_version must be >= 0, got {0}".format(self.context_version)
            )
        if self.deadline_ns is not None and not isinstance(self.deadline_ns, int):
            raise EnvelopeError("RequestEnvelope.deadline_ns must be an integer or None")
        return self

    def expired(self, now_ns: Optional[int] = None) -> bool:
        """True once the wall clock has reached ``deadline_ns``.

        A request with no deadline never expires.
        """
        if self.deadline_ns is None:
            return False
        moment = _now_ns() if now_ns is None else now_ns
        return moment >= self.deadline_ns


# --- response ----------------------------------------------------------------


@dataclass
class ResponseEnvelope:
    """The settled outcome of exactly one :class:`RequestEnvelope`.

    ``status`` is terminal in all four values: a device never revisits a
    response, it emits a new one. ``event_seq`` is the source-node sequence the
    responder had reached, letting the Core stitch the response to its events.
    """

    request_id: str = ""
    status: str = "completed"
    output: Dict[str, Any] = field(default_factory=dict)
    observations: List[Dict[str, Any]] = field(default_factory=list)
    artifacts: List[str] = field(default_factory=list)
    error: Optional[Dict[str, Any]] = None
    metrics: Dict[str, Any] = field(default_factory=dict)
    event_seq: int = 0
    device_id: Optional[str] = None
    schema_version: int = SCHEMA_VERSION

    # -- serialization --------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return _base_dict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ResponseEnvelope":
        data = _coerce_mapping(cls.__name__, data)
        _reject_unknown(cls.__name__, cls, data)
        return cls(**data).validate()

    def wire(self) -> bytes:
        return _dump_canonical(self.to_dict())

    @classmethod
    def unwire(cls, data: bytes) -> "ResponseEnvelope":
        return cls.from_dict(_load_canonical(cls.__name__, data))

    # -- contract -------------------------------------------------------------

    def validate(self) -> "ResponseEnvelope":
        if self.status not in RESPONSE_STATUSES:
            raise EnvelopeError(
                "ResponseEnvelope.status {0!r} not in {1}".format(
                    self.status, ", ".join(RESPONSE_STATUSES)
                )
            )
        data = self.to_dict()
        _raise_if_invalid(type(self).__name__, "response_envelope", data)
        _check_dict_field("ResponseEnvelope", "output", self.output)
        _check_dict_field("ResponseEnvelope", "metrics", self.metrics)
        _check_list_of_dicts("ResponseEnvelope", "observations", self.observations)
        _check_list_of_str("ResponseEnvelope", "artifacts", self.artifacts)
        if self.error is not None:
            _check_dict_field("ResponseEnvelope", "error", self.error)
        if not isinstance(self.event_seq, int) or isinstance(self.event_seq, bool):
            raise EnvelopeError("ResponseEnvelope.event_seq must be an integer")
        if self.event_seq < 0:
            raise EnvelopeError(
                "ResponseEnvelope.event_seq must be >= 0, got {0}".format(self.event_seq)
            )
        return self

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    # -- factories ------------------------------------------------------------

    @classmethod
    def ok_response(
        cls,
        request_id: str,
        output: Optional[Dict[str, Any]] = None,
        **kw: Any
    ) -> "ResponseEnvelope":
        kw.setdefault("observations", [])
        kw.setdefault("artifacts", [])
        response = cls(
            request_id=request_id,
            status="completed",
            output=dict(output or {}),
            **kw
        )
        return response.validate()

    @classmethod
    def failed_response(
        cls,
        request_id: str,
        code: str,
        message: str,
        **kw: Any
    ) -> "ResponseEnvelope":
        details = kw.pop("details", None)
        error: Dict[str, Any] = {"code": code, "message": message}
        if details is not None:
            error["details"] = details
        kw.setdefault("observations", [])
        kw.setdefault("artifacts", [])
        kw.setdefault("output", {})
        response = cls(request_id=request_id, status="failed", error=error, **kw)
        return response.validate()

    @classmethod
    def rejected_response(
        cls,
        request_id: str,
        reason: str,
        **kw: Any
    ) -> "ResponseEnvelope":
        code = kw.pop("code", "rejected")
        details = kw.pop("details", None)
        error: Dict[str, Any] = {"code": code, "message": reason}
        if details is not None:
            error["details"] = details
        kw.setdefault("observations", [])
        kw.setdefault("artifacts", [])
        kw.setdefault("output", {})
        response = cls(request_id=request_id, status="rejected", error=error, **kw)
        return response.validate()


# --- action triad ------------------------------------------------------------


@dataclass
class ActionGoal:
    """A long-running goal handed to a device, resumable from a checkpoint."""

    goal_id: str = ""
    action: str = ""
    agent_id: str = ""
    task_id: Optional[str] = None
    step_id: Optional[str] = None
    target_device: Optional[str] = None
    input: Dict[str, Any] = field(default_factory=dict)
    deadline_ns: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return _drop_none(asdict(self))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ActionGoal":
        data = _coerce_mapping(cls.__name__, data)
        _reject_unknown(cls.__name__, cls, data)
        return cls(**data).validate()

    def validate(self) -> "ActionGoal":
        for name in ("goal_id", "action", "agent_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise EnvelopeError(
                    "ActionGoal.{0} must be a non-empty string".format(name)
                )
        _check_dict_field("ActionGoal", "input", self.input)
        if self.deadline_ns is not None and not isinstance(self.deadline_ns, int):
            raise EnvelopeError("ActionGoal.deadline_ns must be an integer or None")
        return self

    def expired(self, now_ns: Optional[int] = None) -> bool:
        if self.deadline_ns is None:
            return False
        moment = _now_ns() if now_ns is None else now_ns
        return moment >= self.deadline_ns


@dataclass
class ActionFeedback:
    """A mid-flight progress report for one goal.

    ``progress`` is a fraction in ``[0.0, 1.0]``; ``checkpoint`` names the state
    a resumed run would restart from.
    """

    goal_id: str = ""
    status: str = "running"
    progress: float = 0.0
    checkpoint: Optional[str] = None
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return _drop_none(asdict(self))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ActionFeedback":
        data = _coerce_mapping(cls.__name__, data)
        _reject_unknown(cls.__name__, cls, data)
        return cls(**data).validate()

    def validate(self) -> "ActionFeedback":
        if not isinstance(self.goal_id, str) or not self.goal_id.strip():
            raise EnvelopeError("ActionFeedback.goal_id must be a non-empty string")
        if not isinstance(self.status, str) or not self.status.strip():
            raise EnvelopeError("ActionFeedback.status must be a non-empty string")
        if isinstance(self.progress, bool) or not isinstance(self.progress, (int, float)):
            raise EnvelopeError("ActionFeedback.progress must be a number")
        if not 0.0 <= float(self.progress) <= 1.0:
            raise EnvelopeError(
                "ActionFeedback.progress must be within [0.0, 1.0], got {0}".format(self.progress)
            )
        if not isinstance(self.message, str):
            raise EnvelopeError("ActionFeedback.message must be a string")
        return self


@dataclass
class ActionResult:
    """The terminal outcome of an :class:`ActionGoal`."""

    goal_id: str = ""
    status: str = "succeeded"
    result: Dict[str, Any] = field(default_factory=dict)
    error: Optional[Dict[str, Any]] = None
    checkpoint: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return _drop_none(asdict(self))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ActionResult":
        data = _coerce_mapping(cls.__name__, data)
        _reject_unknown(cls.__name__, cls, data)
        return cls(**data).validate()

    def validate(self) -> "ActionResult":
        if not isinstance(self.goal_id, str) or not self.goal_id.strip():
            raise EnvelopeError("ActionResult.goal_id must be a non-empty string")
        if self.status not in ACTION_RESULT_STATUSES:
            raise EnvelopeError(
                "ActionResult.status {0!r} not in {1}".format(
                    self.status, ", ".join(ACTION_RESULT_STATUSES)
                )
            )
        _check_dict_field("ActionResult", "result", self.result)
        if self.error is not None:
            _check_dict_field("ActionResult", "error", self.error)
        if self.status == "failed" and self.error is None:
            raise EnvelopeError("ActionResult.status 'failed' requires an error object")
        return self

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"


# --- constructors ------------------------------------------------------------

_EVENT_ID_KEYS = ("event_id", "device_id", "task_id", "step_id", "causation_id", "timestamp_ns")
_REQUEST_KW_KEYS = (
    "request_id",
    "device_id",
    "task_id",
    "step_id",
    "run_id",
    "context_version",
    "deadline_ns",
    "idempotency_key",
    "schema_version",
)


def make_event(
    topic: str,
    type: str,
    source_node: str,
    agent_id: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    sequence: int = 0,
    **ids: Any
) -> EventEnvelope:
    """Build and validate an :class:`EventEnvelope`.

    ``ids`` accepts ``event_id``, ``device_id``, ``task_id``, ``step_id``,
    ``causation_id`` and ``timestamp_ns``; anything else is a contract error so
    that a typo cannot silently produce an envelope with a dropped field.
    """
    unknown = sorted(set(ids) - set(_EVENT_ID_KEYS))
    if unknown:
        raise EnvelopeError(
            "make_event got unknown keyword arguments: {0}".format(", ".join(unknown))
        )
    event = EventEnvelope(
        event_id=ids.get("event_id") or new_id("evt"),
        sequence=sequence,
        topic=topic,
        type=type,
        source_node=source_node,
        agent_id=agent_id,
        device_id=ids.get("device_id"),
        task_id=ids.get("task_id"),
        step_id=ids.get("step_id"),
        causation_id=ids.get("causation_id"),
        timestamp_ns=ids.get("timestamp_ns") or _now_ns(),
        payload=dict(payload or {}),
    )
    return event.validate()


def make_request(
    capability: str,
    agent_id: str,
    input: Optional[Dict[str, Any]] = None,
    **kw: Any
) -> RequestEnvelope:
    """Build and validate a :class:`RequestEnvelope`."""
    unknown = sorted(set(kw) - set(_REQUEST_KW_KEYS))
    if unknown:
        raise EnvelopeError(
            "make_request got unknown keyword arguments: {0}".format(", ".join(unknown))
        )
    request = RequestEnvelope(
        request_id=kw.get("request_id") or new_id("req"),
        capability=capability,
        agent_id=agent_id,
        device_id=kw.get("device_id"),
        task_id=kw.get("task_id"),
        step_id=kw.get("step_id"),
        run_id=kw.get("run_id"),
        input=dict(input or {}),
        context_version=kw.get("context_version", 0),
        deadline_ns=kw.get("deadline_ns"),
        idempotency_key=kw.get("idempotency_key"),
        schema_version=kw.get("schema_version", SCHEMA_VERSION),
    )
    return request.validate()


def next_sequence(current: int) -> int:
    """The next dense sequence number after ``current``.

    Strictly ``current + 1`` for any integer, so a caller can seed from
    ``-1`` (first event is 0) and stay monotonic forever.
    """
    if isinstance(current, bool) or not isinstance(current, int):
        raise EnvelopeError(
            "next_sequence expects an integer, got {0}".format(type(current).__name__)
        )
    return current + 1


# --- dedupe ------------------------------------------------------------------


class DedupeWindow:
    """A bounded insertion-ordered set of keys.

    Retries, replays and duplicate deliveries all arrive with the same
    idempotency key. The window answers "have I already handled this?" in O(1)
    and evicts the oldest key once ``capacity`` is exceeded, which bounds memory
    on a node that runs for months.
    """

    __slots__ = ("_capacity", "_keys")

    def __init__(self, capacity: int = 4096) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise EnvelopeError(
                "DedupeWindow.capacity must be an integer, got {0}".format(type(capacity).__name__)
            )
        if capacity < 1:
            raise EnvelopeError(
                "DedupeWindow.capacity must be >= 1, got {0}".format(capacity)
            )
        self._capacity = capacity
        self._keys: "OrderedDict[str, None]" = OrderedDict()

    @property
    def capacity(self) -> int:
        return self._capacity

    def seen(self, key: str) -> bool:
        """True when ``key`` is already inside the window. Records nothing."""
        return key in self._keys

    def add(self, key: str) -> bool:
        """Record ``key``. True on first sight, False when it was already known."""
        if key in self._keys:
            return False
        self._keys[key] = None
        while len(self._keys) > self._capacity:
            self._keys.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._keys)

    def __contains__(self, key: object) -> bool:
        return key in self._keys

    def __repr__(self) -> str:
        return "DedupeWindow(capacity={0}, size={1})".format(self._capacity, len(self._keys))
