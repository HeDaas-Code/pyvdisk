"""Local device body: an in-process capability host.

The body owns no transport. It exposes a descriptor the registry can store and
a :meth:`LocalDeviceAgent.handle` that turns a request envelope into a response
envelope. ``pyvdisk.protocol.envelopes`` is deliberately not imported here: the
returned :class:`LocalResponse` is a lightweight stand-in whose field names and
``to_dict()`` output match the wire envelope so integration can swap it 1:1.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..core.records import DeviceRecord
from .registry import DeviceRegistry


class CapabilityError(RuntimeError):
    """Raised for an unknown capability or an unusable capability spec."""


@dataclass
class CapabilitySpec:
    name: str
    handler: Callable[[Dict[str, Any]], Dict[str, Any]]
    risk: str = "low"
    idempotent: bool = True
    timeout_ms: Optional[int] = None

    def validate(self) -> "CapabilitySpec":
        if not isinstance(self.name, str) or not self.name.strip():
            raise CapabilityError("capability name must be a non-empty string")
        if not callable(self.handler):
            raise CapabilityError("capability {0!r} handler is not callable".format(self.name))
        if self.risk not in ("low", "medium", "high"):
            raise CapabilityError("capability {0!r} risk must be low|medium|high, got {1!r}".format(
                self.name, self.risk))
        if self.timeout_ms is not None and (not isinstance(self.timeout_ms, int) or self.timeout_ms <= 0):
            raise CapabilityError("capability {0!r} timeout_ms must be a positive int".format(self.name))
        return self


@dataclass
class LocalResponse:
    """Response envelope stand-in (same field names as ``ResponseEnvelope``)."""

    request_id: str = ""
    status: str = "completed"
    output: Dict[str, Any] = field(default_factory=dict)
    observations: List[Any] = field(default_factory=list)
    artifacts: List[Any] = field(default_factory=list)
    error: Optional[Dict[str, Any]] = None
    metrics: Dict[str, Any] = field(default_factory=dict)
    event_seq: int = 0
    device_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a mapping or an attribute-style envelope."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class LocalDeviceAgent:
    """The body of one device inside the current process."""

    def __init__(self, device_id: str, agent_id: str, capabilities: List[CapabilitySpec],
                 device_type: str = "generic", platform: str = "") -> None:
        if not device_id or not isinstance(device_id, str):
            raise CapabilityError("device_id must be a non-empty string")
        if not agent_id or not isinstance(agent_id, str):
            raise CapabilityError("agent_id must be a non-empty string")
        self.device_id = device_id
        self.agent_id = agent_id
        self.device_type = device_type
        self.platform = platform
        self._capabilities: Dict[str, CapabilitySpec] = {}
        for spec in capabilities or []:
            spec.validate()
            if spec.name in self._capabilities:
                raise CapabilityError("duplicate capability {0!r}".format(spec.name))
            self._capabilities[spec.name] = spec
        self._event_seq = 0

    # -- description ---------------------------------------------------------

    def descriptor(self) -> DeviceRecord:
        return DeviceRecord(
            device_id=self.device_id,
            agent_id=self.agent_id,
            device_type=self.device_type,
            platform=self.platform,
            lifecycle="inactive",
            capabilities=self.capability_names(),
        ).validate()

    def register(self, registry: DeviceRegistry) -> DeviceRecord:
        return registry.register(self.descriptor())

    # -- capabilities --------------------------------------------------------

    def capability_names(self) -> List[str]:
        return list(self._capabilities.keys())

    def capability(self, name: str) -> CapabilitySpec:
        try:
            return self._capabilities[name]
        except KeyError:
            raise CapabilityError("unknown capability {0!r}".format(name))

    def has(self, capability: str) -> bool:
        return capability in self._capabilities

    # -- invocation ----------------------------------------------------------

    def invoke(self, capability: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Run a handler directly, without envelope bookkeeping."""
        spec = self.capability(capability)
        return spec.handler(dict(payload or {}))

    def handle(self, request: Any) -> LocalResponse:
        """Turn a request envelope into a response envelope."""
        request_id = str(_field(request, "request_id", "") or "")
        capability = _field(request, "capability", None)
        payload = _field(request, "payload", None)
        payload = dict(payload or {}) if isinstance(payload, dict) else {}
        self._event_seq += 1

        def respond(status: str, output=None, error=None, started: Optional[float] = None) -> LocalResponse:
            elapsed = 0.0 if started is None else (time.perf_counter() - started) * 1000.0
            return LocalResponse(
                request_id=request_id,
                status=status,
                output=output or {},
                error=error,
                metrics={"duration_ms": round(elapsed, 3), "event_seq": self._event_seq},
                event_seq=self._event_seq,
                device_id=self.device_id,
            )

        started = time.perf_counter()
        if not isinstance(capability, str) or not self.has(capability):
            return respond("rejected", error={
                "code": "unknown_capability",
                "message": "device {0} has no capability {1!r}".format(self.device_id, capability),
            }, started=started)

        spec = self._capabilities[capability]
        try:
            result = spec.handler(payload)
        except Exception as exc:  # noqa: BLE001 - body reports handler failure as data
            return respond("failed", error={
                "code": "handler_error",
                "message": str(exc),
                "capability": capability,
            }, started=started)

        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise CapabilityError(
                "capability {0!r} must return a dict, got {1}".format(capability, type(result).__name__))
        return respond("completed", output=result, started=started)


__all__ = ["CapabilityError", "CapabilitySpec", "LocalResponse", "LocalDeviceAgent"]
