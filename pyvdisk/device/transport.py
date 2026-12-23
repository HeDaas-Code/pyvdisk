"""Device transport: the byte/message pipe between a device agent and the Core.

Two pieces:

* :class:`LoopbackTransport` - two endpoints in one process, used by tests and
  local co-debugging. Messages are handed over as whole objects; no encoding.
* :class:`FramedJSONCodec` - the wire framing used on a real socket/pipe:
  4-byte big-endian length prefix + UTF-8 JSON body. The codec is stateless, so
  a stream reader can keep calling :meth:`FramedJSONCodec.decode` on the
  remainder until it returns ``None`` (a partial frame).

Stdlib only.
"""
from __future__ import annotations

import json
import struct
import time
from collections import deque
from typing import Any, Deque, Dict, Optional, Protocol, Tuple, runtime_checkable

__all__ = [
    "TransportError",
    "Transport",
    "LoopbackTransport",
    "FramedJSONCodec",
]

#: Frame header size: 4-byte unsigned big-endian body length.
FRAME_HEADER = struct.Struct(">I")
HEADER_SIZE = FRAME_HEADER.size


class TransportError(RuntimeError):
    """Raised when a transport cannot send, receive or decode."""


@runtime_checkable
class Transport(Protocol):
    """Anything a :class:`RemoteDeviceAgent` can talk through."""

    def send(self, envelope: Any) -> None:
        ...

    def recv(self, timeout_ms: Optional[int] = None) -> Optional[Any]:
        ...

    def close(self) -> None:
        ...

    @property
    def connected(self) -> bool:
        ...


class LoopbackTransport:
    """Two linked endpoints inside one process.

    ``client, server = LoopbackTransport().pair()`` gives a connected pair:
    whatever ``client.send`` hands over is exactly what ``server.recv`` returns.
    Closing either side unlinks both, so any later ``send`` raises.
    """

    __slots__ = ("_inbox", "_peer", "_closed")

    def __init__(self) -> None:
        self._inbox: Deque[Any] = deque()
        self._peer: Optional["LoopbackTransport"] = None
        self._closed = False

    # -- wiring ---------------------------------------------------------------

    def pair(self) -> Tuple["LoopbackTransport", "LoopbackTransport"]:
        """Bind ``self`` as the client end and a fresh endpoint as the server."""
        if self._peer is not None:
            raise TransportError("LoopbackTransport is already paired")
        if self._closed:
            raise TransportError("LoopbackTransport is closed")
        server = LoopbackTransport()
        self._peer = server
        server._peer = self
        return self, server

    # -- contract -------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._peer is not None and not self._closed

    def send(self, envelope: Any) -> None:
        if self._closed:
            raise TransportError("send on closed LoopbackTransport")
        peer = self._peer
        if peer is None:
            raise TransportError("send on unpaired LoopbackTransport")
        if peer._closed:
            raise TransportError("send to closed LoopbackTransport peer")
        peer._inbox.append(envelope)

    def recv(self, timeout_ms: Optional[int] = None) -> Optional[Any]:
        deadline: Optional[float] = None
        if timeout_ms is not None and timeout_ms > 0:
            deadline = time.monotonic() + (timeout_ms / 1000.0)
        while True:
            if self._inbox:
                return self._inbox.popleft()
            if deadline is None or time.monotonic() >= deadline:
                return None
            time.sleep(0.001)

    def close(self) -> None:
        peer = self._peer
        self._closed = True
        self._peer = None
        if peer is not None and peer._peer is self:
            peer._peer = None
        # Messages already delivered stay readable; nothing new can arrive.
        self._inbox.clear()

    # -- introspection --------------------------------------------------------

    def queue_size(self) -> int:
        return len(self._inbox)

    def __repr__(self) -> str:
        return "LoopbackTransport(connected={0}, queue={1})".format(
            self.connected, len(self._inbox)
        )


class FramedJSONCodec:
    """4-byte big-endian length prefix + UTF-8 JSON object body."""

    @staticmethod
    def encode(payload: Dict[str, Any]) -> bytes:
        if not isinstance(payload, dict):
            raise TransportError(
                "FramedJSONCodec.encode expects a dict, got {0}".format(
                    type(payload).__name__
                )
            )
        try:
            body = json.dumps(
                payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise TransportError("FramedJSONCodec.encode failed: {0}".format(exc))
        return FRAME_HEADER.pack(len(body)) + body

    @staticmethod
    def decode(buffer: bytes) -> Tuple[Optional[Dict[str, Any]], bytes]:
        """Split the first complete frame off ``buffer``.

        Returns ``(message, remainder)``; ``(None, buffer)`` when the buffer does
        not yet hold a whole frame (partial header or partial body).
        """
        if buffer is None:
            raise TransportError("FramedJSONCodec.decode needs bytes")
        data = bytes(buffer)
        if len(data) < HEADER_SIZE:
            return None, data
        (length,) = FRAME_HEADER.unpack_from(data, 0)
        end = HEADER_SIZE + length
        if len(data) < end:
            return None, data
        body = data[HEADER_SIZE:end]
        try:
            message = json.loads(body.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise TransportError("frame body is not valid UTF-8: {0}".format(exc))
        except ValueError as exc:
            raise TransportError("frame body is not JSON: {0}".format(exc))
        if not isinstance(message, dict):
            raise TransportError(
                "frame body must be a JSON object, got {0}".format(
                    type(message).__name__
                )
            )
        return message, data[end:]
