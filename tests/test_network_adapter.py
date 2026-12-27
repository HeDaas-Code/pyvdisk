"""P8 first slice: authenticated stdlib TCP request/response adapter."""
from __future__ import annotations

import socket
import multiprocessing

import pytest

from pyvdisk.adapters.auth import CredentialStore
from pyvdisk.adapters.tcp import CoreTCPServer, TCPClientTransport, TCPServer
from pyvdisk.agent import AgentCore, AgentCoreConfig
from pyvdisk.agent_backends import InMemoryBackend
from pyvdisk.adapters.tcp.session import SessionError, SocketSession
from pyvdisk.core.router import CoreRouter
from pyvdisk.protocol.envelopes import ResponseEnvelope, make_request


def _server_address(server):
    host, port = server.address
    assert host in ("127.0.0.1", "localhost")
    assert port > 0
    return host, port


def _process_handler(request, context):
    return ResponseEnvelope.ok_response(
        request["request_id"], output={"process": context.device_id}
    )


def _failing_handler(request, context):
    raise RuntimeError("bearer-secret")


def _run_server_process(address_queue, stop_event):
    server = TCPServer(request_handler=_process_handler).start()
    address_queue.put(server.address)
    stop_event.wait(10.0)
    server.close()


def test_authenticated_tcp_request_response_and_binding():
    credentials = CredentialStore()
    _metadata, token = credentials.issue("device.desktop", token="test-secret")
    seen = []

    def handler(request, context):
        seen.append((request, context.device_id))
        return ResponseEnvelope.ok_response(
            request["request_id"], output={"echo": request["input"]}
        )

    server = TCPServer(request_handler=handler, credentials=credentials).start()
    client = TCPClientTransport(
        *_server_address(server),
        agent_id="agent.echo",
        device_id="device.desktop",
        credential=token,
    )
    try:
        client.connect()
        request = make_request(
            "file.read",
            "agent.echo",
            {"path": "/reports/q4.md"},
            request_id="req-1",
            device_id="device.desktop",
            idempotency_key="idem-1",
        )
        response = client.call(request)
        assert response.ok
        assert response.output == {"echo": {"path": "/reports/q4.md"}}
        assert seen[0][1] == "device.desktop"
        assert client.heartbeat()
    finally:
        client.close()
        server.close()


def test_revoked_credential_is_rejected_without_exposing_token():
    credentials = CredentialStore()
    metadata, token = credentials.issue("device.desktop", token="secret-value")
    credentials.revoke(metadata.credential_id)
    server = TCPServer(credentials=credentials).start()
    client = TCPClientTransport(
        *_server_address(server),
        agent_id="agent.echo",
        device_id="device.desktop",
        credential=token,
    )
    try:
        with pytest.raises(SessionError, match="authentication failed"):
            client.connect()
        assert "secret-value" not in repr(metadata.to_dict())
    finally:
        client.close()
        server.close()


def test_request_binding_rejects_other_device():
    credentials = CredentialStore()
    _metadata, token = credentials.issue("device.desktop", token="test-secret")
    server = TCPServer(
        request_handler=lambda request, context: ResponseEnvelope.ok_response(
            request["request_id"], output={"ok": True}
        ),
        credentials=credentials,
    ).start()
    client = TCPClientTransport(
        *_server_address(server),
        agent_id="agent.echo",
        device_id="device.desktop",
        credential=token,
    )
    try:
        client.connect()
        request = make_request(
            "file.read", "agent.echo", {}, request_id="req-binding",
            device_id="device.other",
        )
        response = client.call(request)
        assert response.status == "rejected"
        assert response.error["code"] == "device_mismatch"
    finally:
        client.close()
        server.close()


def test_handler_error_does_not_echo_exception_details():
    server = TCPServer(request_handler=_failing_handler).start()
    client = TCPClientTransport(
        *_server_address(server), agent_id="agent.echo", device_id="device.desktop"
    )
    try:
        client.connect()
        response = client.call(make_request(
            "file.read", "agent.echo", {}, request_id="req-error",
            device_id="device.desktop",
        ))
        assert response.status == "rejected"
        assert response.error["message"] == "request handler failed"
        assert "bearer-secret" not in response.error["message"]
    finally:
        client.close()
        server.close()


def test_protocol_rejection_does_not_consume_another_device_session():
    credentials = CredentialStore()
    _metadata, token = credentials.issue("device.desktop", token="test-secret")
    server = TCPServer(credentials=credentials, max_sessions_per_device=1).start()
    good = TCPClientTransport(
        *_server_address(server), agent_id="agent.echo", device_id="device.desktop",
        credential=token,
    )
    bad = None
    try:
        good.connect()
        bad = TCPClientTransport(
            *_server_address(server), agent_id="agent.echo", device_id="device.desktop",
            credential=token, protocol_version="9.9",
        )
        with pytest.raises(SessionError, match="protocol version mismatch"):
            bad.connect()
        good.close()
        good.connect()
        assert good.connected
    finally:
        if bad is not None:
            bad.close()
        good.close()
        server.close()


def test_socket_session_rejects_oversized_frame():
    left, right = socket.socketpair()
    session = SocketSession(left, max_frame_bytes=8)
    try:
        with pytest.raises(SessionError, match="max_frame_bytes"):
            session.send({"payload": "too large"})
    finally:
        session.close()
        right.close()


def test_core_router_idempotency_and_handler_signature():
    class Identity:
        agent_id = "agent.echo"

    class Core:
        identity = Identity()

    router = CoreRouter(Core())
    calls = []

    def handler(request):
        calls.append(request.request_id)
        return {"value": request.input["value"]}

    router.register("echo", handler)
    first = router.handle(make_request(
        "echo", "agent.echo", {"value": 7}, request_id="req-1", idempotency_key="key-1"
    ).to_dict())
    second = router.handle(make_request(
        "echo", "agent.echo", {"value": 8}, request_id="req-2", idempotency_key="key-1"
    ).to_dict())
    assert first.output == {"value": 7}
    assert second.to_dict() == first.to_dict()
    assert calls == ["req-1"]


def test_core_router_rejects_handler_request_id_mismatch():
    class Identity:
        agent_id = "agent.echo"

    class Core:
        identity = Identity()

    router = CoreRouter(Core())
    router.register("echo", lambda request: ResponseEnvelope.ok_response("wrong"))
    response = router.handle(make_request(
        "echo", "agent.echo", {}, request_id="req-correct"
    ).to_dict())
    assert response.status == "rejected"
    assert response.error["code"] == "request_id_mismatch"


def test_core_tcp_server_routes_through_embedded_agent_core():
    core = AgentCore.open(
        backend=InMemoryBackend(),
        config=AgentCoreConfig(agent_id="agent.echo", display_name="Echo"),
    )
    server = CoreTCPServer(core).start()
    server.router.register("echo", lambda request: {"echo": request.input})
    client = TCPClientTransport(
        *_server_address(server),
        agent_id="agent.echo",
        device_id="device.desktop",
    )
    try:
        client.connect()
        response = client.call(make_request(
            "echo", "agent.echo", {"message": "hello"},
            request_id="req-core", device_id="device.desktop",
        ))
        assert response.status == "completed"
        assert response.output == {"echo": {"message": "hello"}}
    finally:
        client.close()
        server.close()
        core.close()


def test_two_independent_processes_exchange_a_framed_request():
    context = multiprocessing.get_context("spawn")
    address_queue = context.Queue()
    stop_event = context.Event()
    process = context.Process(target=_run_server_process, args=(address_queue, stop_event))
    process.start()
    client = None
    try:
        host, port = address_queue.get(timeout=5.0)
        client = TCPClientTransport(
            host, port, agent_id="agent.echo", device_id="device.process"
        )
        client.connect()
        response = client.call(make_request(
            "echo", "agent.echo", {}, request_id="req-process",
            device_id="device.process",
        ))
        assert response.output == {"process": "device.process"}
    finally:
        if client is not None:
            client.close()
        stop_event.set()
        process.join(timeout=5.0)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5.0)
    assert process.exitcode == 0
