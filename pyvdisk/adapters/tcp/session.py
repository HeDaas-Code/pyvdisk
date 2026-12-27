"""Length-framed JSON sessions over a connected socket."""
from __future__ import annotations

import socket
import threading
from typing import Any, Dict, Optional

from ...device.transport import FRAME_HEADER, HEADER_SIZE, FramedJSONCodec, TransportError

__all__ = ["HandshakeError", "SessionError", "SocketSession"]


class SessionError(TransportError):
    """Raised when a socket session closes or violates its frame contract."""


class HandshakeError(SessionError):
    """Raised when hello or authentication negotiation fails."""


class SocketSession:
    """Thread-safe framed JSON I/O for one connected socket."""

    def __init__(self, sock: socket.socket, *, max_frame_bytes: int = 1 << 20,
                 address: Any = None) -> None:
        if not isinstance(max_frame_bytes, int) or max_frame_bytes <= 0:
            raise SessionError("max_frame_bytes must be a positive int")
        self.sock = sock
        self.max_frame_bytes = max_frame_bytes
        self.address = address
        self._send_lock = threading.Lock()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def _read_exact(self, size: int) -> bytes:
        chunks = []
        remaining = size
        while remaining:
            try:
                chunk = self.sock.recv(remaining)
            except socket.timeout:
                raise SessionError("socket receive timed out")
            except OSError as exc:
                raise SessionError("socket receive failed: {0}".format(exc))
            if not chunk:
                raise SessionError("peer closed the socket")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def send(self, payload: Dict[str, Any]) -> None:
        if self._closed:
            raise SessionError("send on closed socket session")
        frame = FramedJSONCodec.encode(payload)
        body_size = len(frame) - HEADER_SIZE
        if body_size > self.max_frame_bytes:
            raise SessionError(
                "frame exceeds max_frame_bytes: {0} > {1}".format(
                    body_size, self.max_frame_bytes
                )
            )
        try:
            with self._send_lock:
                self.sock.sendall(frame)
        except OSError as exc:
            self._closed = True
            raise SessionError("socket send failed: {0}".format(exc))

    def recv(self) -> Dict[str, Any]:
        if self._closed:
            raise SessionError("receive on closed socket session")
        header = self._read_exact(HEADER_SIZE)
        (body_size,) = FRAME_HEADER.unpack(header)
        if body_size > self.max_frame_bytes:
            self.close()
            raise SessionError(
                "frame exceeds max_frame_bytes: {0} > {1}".format(
                    body_size, self.max_frame_bytes
                )
            )
        body = self._read_exact(body_size)
        try:
            message, remainder = FramedJSONCodec.decode(header + body)
        except TransportError as exc:
            self.close()
            raise SessionError(str(exc))
        if message is None or remainder:
            self.close()
            raise SessionError("invalid framed JSON payload")
        return message

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> "SocketSession":
        return self

    def __exit__(self, *exc: Any) -> bool:
        self.close()
        return False
