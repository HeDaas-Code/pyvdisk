"""Synchronous TCP client transport for Agent Core requests."""
from __future__ import annotations

import socket
import threading
import uuid
from typing import Any, Dict, Iterable, Optional

from ...protocol.envelopes import ResponseEnvelope
from .session import HandshakeError, SessionError, SocketSession

__all__ = ["TCPClientTransport"]


PROTOCOL_VERSION = "1.0"


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        payload = to_dict()
        if isinstance(payload, dict):
            return dict(payload)
    raise SessionError("payload must be a dict or expose to_dict()")


class TCPClientTransport:
    """A request/response transport implementing ``call(request)``."""

    def __init__(self, host: str, port: int, *, agent_id: str, device_id: str,
                 credential: Optional[str] = None,
                 capabilities: Optional[Iterable[str]] = None,
                 protocol_version: str = PROTOCOL_VERSION,
                 timeout: float = 5.0,
                 max_frame_bytes: int = 1 << 20) -> None:
        if not isinstance(host, str) or not host.strip():
            raise SessionError("host must be a non-empty string")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
            raise SessionError("port must be an integer in [0, 65535]")
        self.host = host
        self.port = port
        self.agent_id = agent_id
        self.device_id = device_id
        self.credential = credential
        self.capabilities = sorted({str(item) for item in (capabilities or []) if str(item)})
        self.protocol_version = protocol_version
        self.timeout = float(timeout)
        self.max_frame_bytes = max_frame_bytes
        self._session: Optional[SocketSession] = None
        self._call_lock = threading.Lock()
        self._cursors: Dict[str, int] = {}

    @property
    def connected(self) -> bool:
        return self._session is not None and not self._session.closed

    def connect(self) -> None:
        if self.connected:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
        except OSError as exc:
            raise SessionError("TCP connect failed: {0}".format(exc))
        session = SocketSession(sock, max_frame_bytes=self.max_frame_bytes,
                                address=(self.host, self.port))
        try:
            session.send({
                "type": "hello",
                "protocol_version": self.protocol_version,
                "agent_id": self.agent_id,
                "device_id": self.device_id,
                "capabilities": list(self.capabilities),
            })
            hello = session.recv()
            if hello.get("type") == "error":
                raise HandshakeError(hello.get("message", "hello rejected"))
            if hello.get("type") != "hello_ack":
                raise HandshakeError("expected hello_ack")
            if hello.get("protocol_version") != self.protocol_version:
                raise HandshakeError("protocol version mismatch")
            if hello.get("auth_required"):
                if not self.credential:
                    raise HandshakeError("server requires a credential")
                session.send({"type": "authenticate", "token": self.credential})
                authenticated = session.recv()
                if authenticated.get("type") != "authenticated":
                    raise HandshakeError(authenticated.get("message", "authentication failed"))
            self._session = session
        except Exception:
            session.close()
            raise

    def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close()

    def send(self, envelope: Any) -> None:
        """Send a one-way request envelope for RemoteDeviceAgent compatibility."""
        self._ensure_connected()
        payload = _as_dict(envelope)
        request_id = payload.get("request_id") or "req-" + uuid.uuid4().hex[:16]
        self._session.send({"type": "request", "request_id": request_id, "request": payload})

    def ingest_event(self, event: Any) -> Dict[str, Any]:
        """Send one event and wait until the server confirms durable ingest.

        The returned sequence is the Core's sequence for the event topic. A
        caller may safely retry the same event ID after a disconnect.
        """
        self._ensure_connected()
        payload = _as_dict(event)
        event_id = payload.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            raise SessionError("event must have a non-empty event_id")
        with self._call_lock:
            self._session.send({"type": "event", "event_id": event_id, "event": payload})
            while True:
                message = self._session.recv()
                kind = message.get("type")
                if kind == "heartbeat":
                    self._session.send({"type": "heartbeat_ack"})
                    continue
                if message.get("event_id") != event_id:
                    raise SessionError("event acknowledgement ID does not match")
                if kind == "event_nack":
                    raise SessionError("event ingest was not acknowledged: {0}".format(
                        message.get("code", "rejected")))
                if kind != "ack":
                    raise SessionError("expected event acknowledgement, got {0!r}".format(kind))
                topic = message.get("topic")
                sequence = message.get("sequence")
                cursor = message.get("cursor")
                if (not isinstance(topic, str) or type(sequence) is not int
                        or type(cursor) is not int or sequence < 1 or cursor < 1):
                    raise SessionError("event acknowledgement has no durable cursor")
                previous = self._cursors.get(topic, 0)
                if cursor < previous:
                    raise SessionError("event acknowledgement cursor moved backwards")
                self._cursors[topic] = cursor
                return message

    def cursor(self, topic: str) -> int:
        """Return the last server cursor acknowledged for a topic."""
        if not isinstance(topic, str) or not topic:
            raise SessionError("topic must be a non-empty string")
        return self._cursors.get(topic, 0)

    def recv(self, timeout_ms: Optional[int] = None) -> Optional[Any]:
        self._ensure_connected()
        old_timeout = self._session.sock.gettimeout()
        if timeout_ms is not None:
            self._session.sock.settimeout(max(0.0, timeout_ms / 1000.0))
        try:
            return self._session.recv()
        except SessionError as exc:
            if "timed out" in str(exc):
                return None
            raise
        finally:
            self._session.sock.settimeout(old_timeout)

    def call(self, request: Any) -> Any:
        """Send one request and return a validated ``ResponseEnvelope``."""
        self._ensure_connected()
        payload = _as_dict(request)
        request_id = payload.get("request_id") or "req-" + uuid.uuid4().hex[:16]
        payload["request_id"] = request_id
        with self._call_lock:
            self._session.send({"type": "request", "request_id": request_id, "request": payload})
            while True:
                message = self._session.recv()
                kind = message.get("type")
                if kind == "heartbeat":
                    self._session.send({"type": "heartbeat_ack"})
                    continue
                if kind == "event":
                    continue
                if kind != "response":
                    raise SessionError("expected response, got {0!r}".format(kind))
                if message.get("request_id") != request_id:
                    raise SessionError("response request_id does not match request")
                response = message.get("response", {})
                try:
                    return ResponseEnvelope.from_dict(response)
                except Exception:
                    return response

    def heartbeat(self) -> bool:
        self._ensure_connected()
        with self._call_lock:
            self._session.send({"type": "heartbeat"})
            return self._session.recv().get("type") == "heartbeat_ack"

    def _ensure_connected(self) -> None:
        if not self.connected:
            raise SessionError("TCP client is not connected")

    def __enter__(self) -> "TCPClientTransport":
        self.connect()
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.close()
        return False
