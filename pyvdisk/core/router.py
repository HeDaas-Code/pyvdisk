"""Capability request routing for optional Core Host adapters."""
from __future__ import annotations

import inspect
from typing import Any, Callable, Dict, Optional, Tuple

from ..protocol.envelopes import RequestEnvelope, ResponseEnvelope

__all__ = ["CoreRouter", "RouterError"]


class RouterError(RuntimeError):
    """Raised for invalid router configuration or request payloads."""


class CoreRouter:
    """Route authenticated request envelopes to explicitly registered handlers.

    The router owns only the transport boundary.  It does not duplicate task or
    memory semantics.  A handler receives ``(request, session_context)`` and
    may return a ``ResponseEnvelope``, a response mapping, or an output mapping.
    """

    def __init__(self, core: Any) -> None:
        if core is None:
            raise RouterError("core is required")
        self.core = core
        self._handlers: Dict[str, Tuple[Callable[..., Any], Optional[str]]] = {}
        self._idempotent: Dict[str, ResponseEnvelope] = {}

    def register(self, capability: str, handler: Callable[..., Any], *, device_id: Optional[str] = None) -> None:
        if not isinstance(capability, str) or not capability.strip():
            raise RouterError("capability must be a non-empty string")
        if not callable(handler):
            raise RouterError("handler must be callable")
        self._handlers[capability.strip()] = (handler, device_id)

    def unregister(self, capability: str) -> None:
        self._handlers.pop(capability, None)

    def handle(self, request: Dict[str, Any], context: Any = None) -> ResponseEnvelope:
        if isinstance(request, RequestEnvelope):
            envelope = request.validate()
        elif isinstance(request, dict):
            envelope = RequestEnvelope.from_dict(request)
        else:
            return self._reject("", "invalid_request", "request must be an object")
        identity = getattr(self.core, "identity", None)
        agent_id = getattr(identity, "agent_id", None)
        if agent_id and envelope.agent_id != agent_id:
            return self._reject(envelope.request_id, "agent_mismatch", "request agent_id does not match Core")
        if envelope.idempotency_key and envelope.idempotency_key in self._idempotent:
            return self._idempotent[envelope.idempotency_key]
        binding = getattr(context, "device_id", None)
        if binding and envelope.device_id not in (None, binding):
            return self._reject(envelope.request_id, "device_mismatch", "request device_id does not match session")
        entry = self._handlers.get(envelope.capability)
        if entry is None:
            response = self._reject(envelope.request_id, "capability_unhandled", envelope.capability)
        else:
            handler, expected_device = entry
            if expected_device and envelope.device_id not in (None, expected_device):
                response = self._reject(envelope.request_id, "device_mismatch", "capability is bound to another device")
            else:
                response = self._invoke(handler, envelope, context)
        if envelope.idempotency_key:
            self._idempotent[envelope.idempotency_key] = response
        return response

    def _invoke(self, handler: Callable[..., Any], request: RequestEnvelope, context: Any) -> ResponseEnvelope:
        try:
            try:
                signature = inspect.signature(handler)
            except (TypeError, ValueError):
                signature = None
            if signature is not None:
                positional = [
                    parameter for parameter in signature.parameters.values()
                    if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
                ]
                has_varargs = any(
                    parameter.kind == parameter.VAR_POSITIONAL
                    for parameter in signature.parameters.values()
                )
                result = handler(request) if len(positional) <= 1 and not has_varargs else handler(request, context)
            else:
                result = handler(request, context)
        except Exception:
            return self._reject(request.request_id, "handler_error", "request handler failed")
        if isinstance(result, ResponseEnvelope):
            if result.request_id and result.request_id != request.request_id:
                return self._reject(request.request_id, "request_id_mismatch", "handler response request_id does not match request")
            result.request_id = request.request_id
            return result.validate()
        if isinstance(result, dict):
            if "status" in result or "error" in result or "output" in result:
                payload = dict(result)
                payload["request_id"] = request.request_id
                return ResponseEnvelope.from_dict(payload)
            return ResponseEnvelope.ok_response(request.request_id, output=result)
        return ResponseEnvelope.ok_response(request.request_id, output={"value": result})

    @staticmethod
    def _reject(request_id: str, code: str, message: str) -> ResponseEnvelope:
        return ResponseEnvelope.rejected_response(request_id, message, code=code)
