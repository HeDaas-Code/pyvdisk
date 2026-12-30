"""Threaded stdlib TCP server for an embedded Agent Core."""
from __future__ import annotations

import socket
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Set

from ..auth import CredentialStore
from .client import PROTOCOL_VERSION
from .session import HandshakeError, SessionError, SocketSession

__all__ = ["CoreTCPServer", "SessionContext", "TCPServer"]


RequestHandler = Callable[[Dict[str, Any], "SessionContext"], Any]


@dataclass(frozen=True)
class SessionContext:
    """Authenticated identity bound to one socket session."""

    session_id: str
    agent_id: str
    device_id: str
    capabilities: tuple
    address: Any = None


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HandshakeError("{0} must be a non-empty string".format(name))
    return value.strip()


class TCPServer:
    """Accept authenticated framed requests and dispatch them to a callback."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        request_handler: Optional[RequestHandler] = None,
        event_ingest_handler: Optional[Callable[[Dict[str, Any], "SessionContext"], Any]] = None,
        credentials: Optional[CredentialStore] = None,
        protocol_version: str = PROTOCOL_VERSION,
        max_frame_bytes: int = 1 << 20,
        handshake_timeout: float = 5.0,
        idle_timeout: Optional[float] = None,
        max_sessions_per_device: int = 2,
    ) -> None:
        if not isinstance(host, str) or not host.strip():
            raise SessionError("host must be a non-empty string")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
            raise SessionError("port must be an integer in [0, 65535]")
        if max_sessions_per_device < 1:
            raise SessionError("max_sessions_per_device must be >= 1")
        self.host = host
        self.port = port
        self.request_handler = request_handler or self._default_handler
        self.event_ingest_handler = event_ingest_handler
        self.credentials = credentials
        self.protocol_version = protocol_version
        self.max_frame_bytes = max_frame_bytes
        self.handshake_timeout = float(handshake_timeout)
        self.idle_timeout = idle_timeout
        self.max_sessions_per_device = max_sessions_per_device
        self._listener: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._workers: Set[threading.Thread] = set()
        self._workers_lock = threading.Lock()
        self._sessions: Set[SocketSession] = set()
        self._sessions_lock = threading.Lock()
        self._device_counts: Dict[str, int] = {}
        self._device_lock = threading.Lock()

    @property
    def address(self):
        if self._listener is None:
            return None
        return self._listener.getsockname()

    @property
    def running(self) -> bool:
        return self._listener is not None and not self._stop.is_set()

    def start(self) -> "TCPServer":
        if self.running:
            return self
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((self.host, self.port))
        listener.listen()
        listener.settimeout(0.25)
        self._listener = listener
        self._stop.clear()
        self._thread = threading.Thread(target=self.serve_forever, name="pyvdisk-tcp", daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        listener = self._listener
        if listener is None:
            raise SessionError("TCPServer.start() must be called first")
        while not self._stop.is_set():
            try:
                client, address = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                raise
            worker = threading.Thread(
                target=self._serve_client,
                args=(client, address),
                name="pyvdisk-tcp-client",
                daemon=True,
            )
            with self._workers_lock:
                self._workers.add(worker)
            worker.start()

    def close(self) -> None:
        self._stop.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._workers_lock:
            workers = list(self._workers)
        with self._sessions_lock:
            sessions = list(self._sessions)
        for session in sessions:
            session.close()
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=2.0)

    def _serve_client(self, sock: socket.socket, address: Any) -> None:
        device_id = None
        device_acquired = False
        session = None
        try:
            sock.settimeout(self.handshake_timeout)
            session = SocketSession(sock, max_frame_bytes=self.max_frame_bytes, address=address)
            with self._sessions_lock:
                self._sessions.add(session)
            with session:
                hello = session.recv()
                if hello.get("type") != "hello":
                    raise HandshakeError("first frame must be hello")
                protocol_version = _text(hello.get("protocol_version"), "protocol_version")
                agent_id = _text(hello.get("agent_id"), "agent_id")
                device_id = _text(hello.get("device_id"), "device_id")
                if protocol_version != self.protocol_version:
                    session.send({"type": "error", "code": "protocol_mismatch", "message": "protocol version mismatch"})
                    return
                capabilities = hello.get("capabilities", [])
                if not isinstance(capabilities, list) or any(not isinstance(item, str) for item in capabilities):
                    raise HandshakeError("capabilities must be a list of strings")
                session_id = "session-" + uuid.uuid4().hex[:16]
                session.send({
                    "type": "hello_ack",
                    "protocol_version": self.protocol_version,
                    "auth_required": self.credentials is not None,
                    "session_id": session_id,
                })
                if self.credentials is not None:
                    auth = session.recv()
                    if auth.get("type") != "authenticate":
                        raise HandshakeError("authentication is required")
                    token = auth.get("token")
                    if self.credentials.verify(device_id, token) is None:
                        session.send({"type": "error", "code": "unauthorized", "message": "authentication failed"})
                        return
                    session.send({"type": "authenticated"})
                self._acquire_device(device_id)
                device_acquired = True
                context = SessionContext(
                    session_id=session_id,
                    agent_id=agent_id,
                    device_id=device_id,
                    capabilities=tuple(capabilities),
                    address=address,
                )
                sock.settimeout(self.idle_timeout)
                while not self._stop.is_set():
                    message = session.recv()
                    kind = message.get("type")
                    if kind == "heartbeat":
                        session.send({"type": "heartbeat_ack"})
                        continue
                    if kind == "event":
                        try:
                            if self.event_ingest_handler is None:
                                raise SessionError("event ingest is not configured")
                            acknowledgement = self.event_ingest_handler(message, context)
                            if not isinstance(acknowledgement, dict):
                                raise SessionError("event ingest returned an invalid acknowledgement")
                            session.send({"type": "ack", **acknowledgement})
                        except Exception as exc:
                            nack = {"type": "event_nack", "event_id": message.get("event_id"),
                                    "code": "persistence_failed"}
                            if hasattr(exc, "expected") and hasattr(exc, "cursor"):
                                nack.update({
                                    "code": "gap",
                                    "topic": getattr(exc, "topic", ""),
                                    "expected_sequence": exc.expected,
                                    "cursor": exc.cursor,
                                })
                            session.send(nack)
                        continue
                    if kind != "request":
                        session.send({"type": "error", "code": "bad_message", "message": "expected request"})
                        continue
                    request_id = message.get("request_id")
                    request = message.get("request")
                    if not isinstance(request_id, str) or not request_id.strip() or not isinstance(request, dict):
                        session.send({"type": "response", "request_id": request_id, "response": {
                            "request_id": request_id or "",
                            "status": "rejected",
                            "output": {},
                            "observations": [],
                            "artifacts": [],
                            "error": {"code": "invalid_request", "message": "request must be an object"},
                            "metrics": {},
                            "event_seq": 0,
                        }})
                        continue
                    response = self._dispatch(request, context)
                    if hasattr(response, "to_dict"):
                        response = response.to_dict()
                    if not isinstance(response, dict):
                        response = {"status": "completed", "output": {"value": response}}
                    response = dict(response)
                    response["request_id"] = request_id
                    session.send({"type": "response", "request_id": request_id,
                                  "response": response})
        except (HandshakeError, SessionError, OSError):
            pass
        finally:
            if session is not None:
                with self._sessions_lock:
                    self._sessions.discard(session)
            if device_acquired and device_id is not None:
                self._release_device(device_id)
            current = threading.current_thread()
            with self._workers_lock:
                self._workers.discard(current)

    def _dispatch(self, request: Dict[str, Any], context: SessionContext) -> Any:
        if request.get("agent_id") not in (None, context.agent_id):
            return self._rejected(request, "agent_mismatch", "request agent_id does not match session")
        if request.get("device_id") not in (None, context.device_id):
            return self._rejected(request, "device_mismatch", "request device_id does not match session")
        try:
            return self.request_handler(request, context)
        except Exception:
            return self._rejected(request, "handler_error", "request handler failed")

    @staticmethod
    def _rejected(request: Dict[str, Any], code: str, message: str) -> Dict[str, Any]:
        return {
            "request_id": request.get("request_id", ""),
            "status": "rejected",
            "output": {},
            "observations": [],
            "artifacts": [],
            "error": {"code": code, "message": message},
            "metrics": {},
            "event_seq": 0,
        }

    @staticmethod
    def _default_handler(request: Dict[str, Any], context: SessionContext) -> Dict[str, Any]:
        return TCPServer._rejected(request, "unhandled", "no request handler is configured")

    def _acquire_device(self, device_id: str) -> None:
        with self._device_lock:
            count = self._device_counts.get(device_id, 0)
            if count >= self.max_sessions_per_device:
                raise HandshakeError("device has too many active sessions")
            self._device_counts[device_id] = count + 1

    def _release_device(self, device_id: str) -> None:
        with self._device_lock:
            count = self._device_counts.get(device_id, 0)
            if count <= 1:
                self._device_counts.pop(device_id, None)
            else:
                self._device_counts[device_id] = count - 1


class CoreTCPServer(TCPServer):
    """TCP server that routes request envelopes through a CoreRouter."""

    def __init__(self, core: Any, host: str = "127.0.0.1", port: int = 0, **kwargs: Any) -> None:
        from ...core.router import CoreRouter

        self.core = core
        self.router = CoreRouter(core)
        super().__init__(host, port, request_handler=self.router.handle,
                         event_ingest_handler=self._ingest_event, **kwargs)

    def _ingest_event(self, message: Dict[str, Any], context: SessionContext) -> Dict[str, Any]:
        """Persist a validated device event before acknowledging its Core cursor."""
        from ...protocol.envelopes import EventEnvelope

        raw = message.get("event")
        event = EventEnvelope.from_dict(raw)
        if message.get("event_id") != event.event_id:
            raise SessionError("event_id does not match event envelope")
        if event.agent_id != context.agent_id or event.device_id not in (None, context.device_id):
            raise SessionError("event identity does not match authenticated session")
        result = self.core.events.ingest(event, device_id=context.device_id)
        if result.local_sequence < 1:
            raise SessionError("source sequence already belongs to another event")
        return {"event_id": event.event_id, "topic": event.topic,
                "sequence": result.local_sequence, "cursor": result.cursor}
