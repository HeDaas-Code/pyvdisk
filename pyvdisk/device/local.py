"""Local device body: an in-process capability host.

Pass the device directly to ``core.tasks.run(..., transport=device)`` to
dispatch validated requests in process. The original ``handle`` interface
also accepts lightweight requests from local callers.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..core.records import DeviceRecord
from ..protocol.envelopes import RequestEnvelope, ResponseEnvelope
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
    """Legacy handle() result, including null fields in its dictionary."""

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

    def call(self, request: RequestEnvelope) -> ResponseEnvelope:
        """Dispatch a protocol request to an explicitly registered local handler."""
        request.validate()

        def reject(code: str, message: str) -> ResponseEnvelope:
            return ResponseEnvelope.rejected_response(
                request.request_id, message, code=code, device_id=self.device_id,
                event_seq=self._event_seq,
            )

        if request.agent_id != self.agent_id:
            return reject("agent_mismatch", "request belongs to another agent")
        if request.device_id not in (None, self.device_id):
            return reject("device_mismatch", "request targets another device")
        if request.expired():
            return reject("deadline_exceeded", "request deadline has passed")
        return self._execute(request.request_id, request.capability, dict(request.input)).validate()

    def handle(self, request: Any) -> LocalResponse:
        """Invoke a local handler, accepting legacy payload only when input is absent."""
        if isinstance(request, dict) and "agent_id" in request and "input" in request:
            request = RequestEnvelope.from_dict(request)
        if isinstance(request, RequestEnvelope):
            response = self.call(request)
        else:
            payload = _field(request, "input", _field(request, "payload"))
            response = self._execute(
                str(_field(request, "request_id") or ""),
                _field(request, "capability"),
                dict(payload) if isinstance(payload, dict) else {},
            )
        fields = vars(response).copy()
        del fields["schema_version"]
        return LocalResponse(**fields)

    def _execute(self, request_id: str, capability: str, payload: Dict[str, Any]) -> ResponseEnvelope:
        self._event_seq += 1
        sequence = self._event_seq
        started = time.perf_counter()

        def respond(status: str, output=None, error=None) -> ResponseEnvelope:
            elapsed = (time.perf_counter() - started) * 1000.0
            return ResponseEnvelope(
                request_id=request_id,
                status=status,
                output=output or {},
                error=error,
                metrics={"duration_ms": round(elapsed, 3), "event_seq": sequence},
                event_seq=sequence,
                device_id=self.device_id,
            )

        if not isinstance(capability, str) or not self.has(capability):
            return respond("rejected", error={
                "code": "unknown_capability",
                "message": "device {0} has no capability {1!r}".format(self.device_id, capability),
            })

        spec = self._capabilities[capability]
        try:
            result = spec.handler(payload)
        except Exception as exc:  # noqa: BLE001 - body reports handler failure as data
            return respond("failed", error={
                "code": "handler_error",
                "message": str(exc),
                "capability": capability,
            })

        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise CapabilityError(
                "capability {0!r} must return a dict, got {1}".format(capability, type(result).__name__))
        return respond("completed", output=result)


__all__ = ["CapabilityError", "CapabilitySpec", "LocalResponse", "LocalDeviceAgent"]
