"""Remote device body: online send, offline queue, reconnect catch-up.

A remote device is occasionally connected. While the link is up, envelopes go
straight out; the moment the transport raises :class:`TransportError` they are
parked in a bounded :class:`OfflineQueue` and replayed in arrival order once the
link returns. Observations carry a monotonic local ``sequence`` so the Core can
order a catch-up burst and spot a gap.

Stdlib only.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

from .transport import Transport, TransportError

try:  # colleague-owned; present in this checkout
    from ..protocol.envelopes import (
        EventEnvelope,
        RequestEnvelope,
        ResponseEnvelope,
        make_event,
    )
except Exception:  # pragma: no cover - fallback keeps this module importable
    EventEnvelope = None  # type: ignore[assignment]
    RequestEnvelope = None  # type: ignore[assignment]
    ResponseEnvelope = None  # type: ignore[assignment]
    make_event = None  # type: ignore[assignment]

__all__ = [
    "RemoteDeviceError",
    "PendingItem",
    "OfflineQueue",
    "LocalResponse",
    "RemoteDeviceAgent",
]

#: Pending item kinds.
PENDING_KINDS = ("request", "observation", "heartbeat", "ack")

_RESPONSE_STATUSES = ("completed", "failed", "cancelled", "rejected")


class RemoteDeviceError(RuntimeError):
    """Raised for a misuse of the remote agent (bad queue size, bad state)."""


@dataclass
class PendingItem:
    """One envelope waiting for a link, with the time it was parked."""

    kind: str
    payload: Dict[str, Any]
    created_at_ns: int
    sequence: Optional[int] = None

    def validate(self) -> "PendingItem":
        if self.kind not in PENDING_KINDS:
            raise RemoteDeviceError(
                "PendingItem.kind must be one of {0}, got {1!r}".format(
                    ", ".join(PENDING_KINDS), self.kind
                )
            )
        if not isinstance(self.payload, dict):
            raise RemoteDeviceError(
                "PendingItem.payload must be a dict, got {0}".format(
                    type(self.payload).__name__
                )
            )
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, (int, type(None))):
            raise RemoteDeviceError("PendingItem.sequence must be an int or None")
        return self

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "kind": self.kind,
            "payload": dict(self.payload),
            "created_at_ns": self.created_at_ns,
        }
        if self.sequence is not None:
            data["sequence"] = self.sequence
        return data


class OfflineQueue:
    """FIFO of pending items with a hard ceiling.

    At ``max_items`` the oldest item is dropped and ``dropped`` counts it, so a
    device that stays offline for a week cannot exhaust memory.
    """

    __slots__ = ("_max_items", "_items", "_dropped")

    def __init__(self, max_items: int = 1024) -> None:
        if isinstance(max_items, bool) or not isinstance(max_items, int):
            raise RemoteDeviceError(
                "OfflineQueue.max_items must be an int, got {0}".format(
                    type(max_items).__name__
                )
            )
        if max_items < 1:
            raise RemoteDeviceError(
                "OfflineQueue.max_items must be >= 1, got {0}".format(max_items)
            )
        self._max_items = max_items
        self._items: Deque[PendingItem] = deque()
        self._dropped = 0

    @property
    def max_items(self) -> int:
        return self._max_items

    @property
    def dropped(self) -> int:
        return self._dropped

    def enqueue(self, item: PendingItem) -> None:
        if not isinstance(item, PendingItem):
            raise RemoteDeviceError(
                "OfflineQueue.enqueue expects a PendingItem, got {0}".format(
                    type(item).__name__
                )
            )
        item.validate()
        self._items.append(item)
        while len(self._items) > self._max_items:
            self._items.popleft()
            self._dropped += 1

    def drain(self, limit: Optional[int] = None) -> List[PendingItem]:
        if limit is None:
            taken = list(self._items)
            self._items.clear()
            return taken
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise RemoteDeviceError("OfflineQueue.drain limit must be an int or None")
        if limit < 0:
            raise RemoteDeviceError("OfflineQueue.drain limit must be >= 0")
        taken = []
        while self._items and len(taken) < limit:
            taken.append(self._items.popleft())
        return taken

    def peek_all(self) -> List[PendingItem]:
        return list(self._items)

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:
        return "OfflineQueue(size={0}, max={1}, dropped={2})".format(
            len(self._items), self._max_items, self._dropped
        )


@dataclass
class LocalResponse:
    """Minimal stand-in for ``ResponseEnvelope`` when the protocol package is absent.

    Field names line up with ``ResponseEnvelope`` so consumers can read either.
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

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "request_id": self.request_id,
            "status": self.status,
            "output": dict(self.output),
            "observations": list(self.observations),
            "artifacts": list(self.artifacts),
            "metrics": dict(self.metrics),
            "event_seq": self.event_seq,
        }
        if self.error is not None:
            data["error"] = dict(self.error)
        if self.device_id is not None:
            data["device_id"] = self.device_id
        return data

    @property
    def ok(self) -> bool:
        return self.status == "completed"


_ENVELOPE_BY_KIND = {
    "request": RequestEnvelope,
    "observation": EventEnvelope,
    "ack": ResponseEnvelope,
}


def _payload_of(envelope: Any) -> Dict[str, Any]:
    """Wire form of whatever was handed to ``submit``."""
    to_dict = getattr(envelope, "to_dict", None)
    if callable(to_dict):
        data = to_dict()
        if isinstance(data, dict):
            return dict(data)
    if isinstance(envelope, dict):
        return dict(envelope)
    raise RemoteDeviceError(
        "envelope must be a dict or expose to_dict(), got {0}".format(
            type(envelope).__name__
        )
    )


def _kind_of(envelope: Any, payload: Dict[str, Any]) -> str:
    name = type(envelope).__name__
    if name.endswith("Request"):
        return "request"
    if name.endswith("Response"):
        return "ack"
    if name.endswith("Event") or "topic" in payload:
        return "observation"
    return "request"


class RemoteDeviceAgent:
    """One device body: sends when online, queues when not, replays on reconnect."""

    def __init__(
        self,
        device_id: str,
        agent_id: str,
        capabilities: List[str],
        transport: Transport,
        queue: Optional[OfflineQueue] = None,
    ) -> None:
        if not device_id or not str(device_id).strip():
            raise RemoteDeviceError("device_id must be a non-empty string")
        if not agent_id or not str(agent_id).strip():
            raise RemoteDeviceError("agent_id must be a non-empty string")
        self.device_id = device_id
        self.agent_id = agent_id
        self.capabilities = list(capabilities)
        self.transport = transport
        self.queue = queue if queue is not None else OfflineQueue()
        self._sequence = 0
        self._want_online = False

    # -- link state -----------------------------------------------------------

    def connect(self) -> None:
        """Bring the link up. A transport without ``connect`` is already wired."""
        connect = getattr(self.transport, "connect", None)
        if callable(connect):
            connect()
        self._want_online = True
        if not self.transport.connected:
            raise TransportError("transport did not reach connected state")

    def disconnect(self) -> None:
        self._want_online = False
        try:
            self.transport.close()
        except TransportError:
            pass

    @property
    def online(self) -> bool:
        return bool(self._want_online and self.transport.connected)

    # -- outbound -------------------------------------------------------------

    def submit(self, envelope: Any) -> bool:
        """Send now when online; park in the queue and return ``False`` otherwise."""
        payload = _payload_of(envelope)
        if self.online:
            try:
                self.transport.send(envelope)
                return True
            except TransportError:
                self._want_online = False
        self._enqueue(_kind_of(envelope, payload), payload)
        return False

    def _enqueue(self, kind: str, payload: Dict[str, Any]) -> PendingItem:
        sequence = payload.get("sequence")
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            sequence = None
        item = PendingItem(
            kind=kind,
            payload=payload,
            created_at_ns=time.time_ns(),
            sequence=sequence,
        )
        self.queue.enqueue(item)
        return item

    def record_observation(self, topic: str, payload: Dict[str, Any]) -> None:
        """Record a fact with the next local sequence number and ship it."""
        if not isinstance(topic, str) or not topic.strip():
            raise RemoteDeviceError("topic must be a non-empty string")
        if not isinstance(payload, dict):
            raise RemoteDeviceError(
                "observation payload must be a dict, got {0}".format(
                    type(payload).__name__
                )
            )
        self._sequence += 1
        sequence = self._sequence
        if make_event is not None:
            envelope: Any = make_event(
                topic=topic,
                type="observation",
                source_node=self.device_id,
                agent_id=self.agent_id,
                sequence=sequence,
                payload=dict(payload),
                device_id=self.device_id,
            )
        else:  # pragma: no cover - only without the protocol package
            envelope = {
                "event_id": "",
                "sequence": sequence,
                "topic": topic,
                "type": "observation",
                "source_node": self.device_id,
                "agent_id": self.agent_id,
                "device_id": self.device_id,
                "payload": dict(payload),
            }
        self.submit(envelope)

    def flush(self) -> int:
        """Replay queued items in arrival order. Stops at the first failure."""
        if not self.online:
            return 0
        sent = 0
        while len(self.queue):
            pending = self.queue.peek_all()[0]
            try:
                self.transport.send(self._rebuild(pending))
            except TransportError:
                self._want_online = False
                break
            self.queue.drain(1)
            sent += 1
        return sent

    def _rebuild(self, item: PendingItem) -> Any:
        cls = _ENVELOPE_BY_KIND.get(item.kind)
        if cls is not None:
            try:
                return cls.from_dict(dict(item.payload))
            except Exception:
                pass
        return dict(item.payload)

    # -- inbound --------------------------------------------------------------

    def poll(self) -> Optional[Any]:
        """Take one inbound message, or ``None`` when there is none."""
        try:
            return self.transport.recv()
        except TransportError:
            self._want_online = False
            return None

    def handle(self, request: Any, handlers: Dict[str, Callable]) -> Any:
        """Run ``handlers[capability]`` and return a response-shaped object."""
        if isinstance(request, dict):
            payload = request
        else:
            to_dict = getattr(request, "to_dict", None)
            payload = to_dict() if callable(to_dict) else {}
            if not isinstance(payload, dict):
                payload = {}
        capability = getattr(request, "capability", None) or payload.get("capability", "")
        request_id = getattr(request, "request_id", None) or payload.get("request_id", "")

        handler = handlers.get(capability) if isinstance(handlers, dict) else None
        if handler is None:
            return self._respond(
                request_id,
                "failed",
                output={},
                error={
                    "code": "no_handler",
                    "message": "no handler registered for capability {0!r}".format(capability),
                },
            )
        try:
            result = handler(request)
        except Exception as exc:  # handler failure is data, not a crash
            return self._respond(
                request_id,
                "failed",
                output={},
                error={
                    "code": "handler_error",
                    "message": "{0}: {1}".format(type(exc).__name__, exc),
                },
            )
        if isinstance(result, dict):
            output = dict(result)
        elif result is None:
            output = {}
        else:
            output = {"result": result}
        return self._respond(request_id, "completed", output=output)

    def _respond(
        self,
        request_id: str,
        status: str,
        output: Dict[str, Any],
        error: Optional[Dict[str, Any]] = None,
    ) -> Any:
        if ResponseEnvelope is not None:
            try:
                if status == "completed":
                    return ResponseEnvelope.ok_response(
                        request_id=request_id,
                        output=output,
                        device_id=self.device_id,
                        event_seq=self._sequence,
                    )
                return ResponseEnvelope.failed_response(
                    request_id=request_id,
                    code=error["code"],
                    message=error["message"],
                    device_id=self.device_id,
                    event_seq=self._sequence,
                )
            except Exception:
                pass
        return LocalResponse(
            request_id=request_id,
            status=status if status in _RESPONSE_STATUSES else "failed",
            output=output,
            error=error,
            event_seq=self._sequence,
            device_id=self.device_id,
        )

    # -- introspection --------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "agent_id": self.agent_id,
            "online": self.online,
            "connected": bool(self.transport.connected),
            "queue": len(self.queue),
            "queue_dropped": self.queue.dropped,
            "sequence": self._sequence,
            "capabilities": list(self.capabilities),
        }
