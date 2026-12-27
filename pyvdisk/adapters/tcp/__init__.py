"""Stdlib TCP adapters for an embedded Agent Core."""

from .client import TCPClientTransport
from .server import CoreTCPServer, SessionContext, TCPServer
from .session import HandshakeError, SessionError, SocketSession

__all__ = [
    "CoreTCPServer",
    "HandshakeError",
    "SessionContext",
    "SessionError",
    "SocketSession",
    "TCPClientTransport",
    "TCPServer",
]
