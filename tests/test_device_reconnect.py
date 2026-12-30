"""Remote device agent: transport framing, loopback link, offline queue, reconnect.

unittest style, stdlib only.
"""
from __future__ import annotations

import json
import struct
import unittest

from pyvdisk.device.remote import (
    LocalResponse,
    OfflineQueue,
    PendingItem,
    RemoteDeviceAgent,
    RemoteDeviceError,
)
from pyvdisk.device.transport import (
    FramedJSONCodec,
    LoopbackTransport,
    TransportError,
)
from pyvdisk.protocol.envelopes import EventEnvelope, RequestEnvelope, ResponseEnvelope


class FailingTransport:
    """Loopback wrapper that refuses every send after ``fail_after`` successes."""

    def __init__(self, inner, fail_after=0):
        self.inner = inner
        self.fail_after = fail_after
        self.sends = 0
        self.closed = False

    @property
    def connected(self):
        return not self.closed and self.inner.connected

    def send(self, envelope):
        if self.sends >= self.fail_after:
            raise TransportError("link down")
        self.sends += 1
        self.inner.send(envelope)

    def recv(self, timeout_ms=None):
        return self.inner.recv(timeout_ms)

    def close(self):
        self.closed = True
        self.inner.close()


def make_agent(transport, queue=None, capabilities=None):
    return RemoteDeviceAgent(
        device_id="dev-1",
        agent_id="agent-1",
        capabilities=capabilities or ["fs.read"],
        transport=transport,
        queue=queue,
    )


def make_request(request_id="req-1", capability="fs.read", value=1):
    return RequestEnvelope(
        request_id=request_id,
        capability=capability,
        agent_id="agent-1",
        device_id="dev-1",
        input={"value": value},
    )


class FramedJSONCodecTests(unittest.TestCase):
    def test_encode_uses_big_endian_length_prefix(self):
        frame = FramedJSONCodec.encode({"a": 1})
        self.assertEqual(frame[:4], struct.pack(">I", len(frame) - 4))
        self.assertEqual(json.loads(frame[4:].decode("utf-8")), {"a": 1})

    def test_decode_reassembles_a_single_frame(self):
        frame = FramedJSONCodec.encode({"hello": "世界"})
        message, remainder = FramedJSONCodec.decode(frame)
        self.assertEqual(message, {"hello": "世界"})
        self.assertEqual(remainder, b"")

    def test_decode_splits_two_messages_in_one_buffer(self):
        first = FramedJSONCodec.encode({"n": 1})
        second = FramedJSONCodec.encode({"n": 2})
        buffer = first + second

        msg1, rest = FramedJSONCodec.decode(buffer)
        self.assertEqual(msg1, {"n": 1})
        self.assertEqual(rest, second)

        msg2, rest = FramedJSONCodec.decode(rest)
        self.assertEqual(msg2, {"n": 2})
        self.assertEqual(rest, b"")

    def test_decode_returns_none_for_partial_frames(self):
        frame = FramedJSONCodec.encode({"n": 1})
        for cut in (0, 2, 4, len(frame) - 1):
            msg, rest = FramedJSONCodec.decode(frame[:cut])
            self.assertIsNone(msg)
            self.assertEqual(rest, frame[:cut])

    def test_decode_rejects_non_object_body(self):
        body = b"[1,2]"
        buffer = struct.pack(">I", len(body)) + body
        with self.assertRaises(TransportError):
            FramedJSONCodec.decode(buffer)


class LoopbackTransportTests(unittest.TestCase):
    def test_pair_delivers_both_directions(self):
        client, server = LoopbackTransport().pair()
        self.assertTrue(client.connected)
        self.assertTrue(server.connected)

        client.send({"from": "client"})
        server.send({"from": "server"})

        self.assertEqual(server.recv(), {"from": "client"})
        self.assertEqual(client.recv(), {"from": "server"})
        self.assertEqual(client.queue_size(), 0)
        self.assertEqual(server.queue_size(), 0)

    def test_recv_on_empty_queue_returns_none(self):
        client, server = LoopbackTransport().pair()
        self.assertIsNone(server.recv())
        self.assertIsNone(server.recv(timeout_ms=20))

    def test_send_after_close_raises_on_both_ends(self):
        client, server = LoopbackTransport().pair()
        client.send({"n": 1})
        client.close()

        self.assertFalse(client.connected)
        self.assertFalse(server.connected)
        with self.assertRaises(TransportError):
            client.send({"n": 2})
        with self.assertRaises(TransportError):
            server.send({"n": 3})
        # Already-delivered message stays readable; nothing new can arrive.
        self.assertEqual(server.recv(), {"n": 1})
        self.assertIsNone(server.recv())

    def test_send_unpaired_raises(self):
        lone = LoopbackTransport()
        self.assertFalse(lone.connected)
        with self.assertRaises(TransportError):
            lone.send({"n": 1})


class RemoteDeviceAgentOnlineTests(unittest.TestCase):
    def test_submit_sends_when_online(self):
        client, server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()
        self.assertTrue(agent.online)

        self.assertTrue(agent.submit(make_request()))
        received = server.recv()
        self.assertIsInstance(received, RequestEnvelope)
        self.assertEqual(received.request_id, "req-1")
        self.assertEqual(received.capability, "fs.read")
        self.assertEqual(agent.status()["queue"], 0)

    def test_submit_queues_and_returns_false_when_offline(self):
        client, server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()
        agent.disconnect()
        self.assertFalse(agent.online)

        self.assertFalse(agent.submit(make_request("req-offline")))
        self.assertEqual(len(agent.queue), 1)
        self.assertIsNone(server.recv())

    def test_submit_converts_transport_error_to_enqueue(self):
        client, server = LoopbackTransport().pair()
        transport = FailingTransport(client, fail_after=0)
        agent = make_agent(transport)
        agent.connect()

        self.assertFalse(agent.submit(make_request("req-broken")))
        self.assertEqual(len(agent.queue), 1)
        self.assertEqual(agent.queue.peek_all()[0].kind, "request")
        self.assertFalse(agent.online)

    def test_offline_responses_replay_as_responses_including_serialized_errors(self):
        client, server = LoopbackTransport().pair()
        agent = make_agent(client)
        ok = agent.handle(make_request("r1"), {"fs.read": lambda req: req.input})
        failed = agent.handle(make_request("r2"), {})
        agent.submit(ok)
        agent.submit(failed.to_dict())
        self.assertEqual([row.kind for row in agent.queue.peek_all()], ["ack", "ack"])
        agent.connect()
        self.assertEqual(agent.flush(), 2)
        for expected in (ok, failed):
            replayed = server.recv()
            self.assertIsInstance(replayed, ResponseEnvelope)
            self.assertEqual(replayed, expected)

    def test_flush_replays_in_arrival_order_after_reconnect(self):
        client, server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()

        agent.record_observation("dev.telemetry", {"seq": 1})
        agent.disconnect()

        agent.submit(make_request("req-a"))
        agent.record_observation("dev.telemetry", {"seq": 2})
        agent.record_observation("dev.telemetry", {"seq": 3})
        self.assertEqual(len(agent.queue), 3)
        self.assertEqual(agent.flush(), 0)

        new_client, new_server = LoopbackTransport().pair()
        agent.transport = new_client
        agent.connect()
        self.assertTrue(agent.online)
        self.assertEqual(agent.flush(), 3)
        self.assertEqual(len(agent.queue), 0)

        one = new_server.recv()
        two = new_server.recv()
        three = new_server.recv()
        self.assertEqual(one.request_id, "req-a")
        self.assertEqual(two.payload, {"seq": 2})
        self.assertEqual(three.payload, {"seq": 3})
        self.assertIsNone(new_server.recv())
        self.assertEqual(agent.queue.dropped, 0)


class OfflineQueueTests(unittest.TestCase):
    def test_enqueue_evicts_oldest_and_counts_dropped(self):
        queue = OfflineQueue(max_items=2)
        for index in range(3):
            queue.enqueue(PendingItem(kind="request", payload={"i": index}, created_at_ns=index))

        self.assertEqual(len(queue), 2)
        self.assertEqual(queue.dropped, 1)
        self.assertEqual([item.payload["i"] for item in queue.peek_all()], [1, 2])

    def test_drain_honours_limit_and_order(self):
        queue = OfflineQueue(max_items=8)
        for index in range(4):
            queue.enqueue(PendingItem(kind="observation", payload={"i": index}, created_at_ns=index))
        first = queue.drain(2)
        self.assertEqual([item.payload["i"] for item in first], [0, 1])
        self.assertEqual([item.payload["i"] for item in queue.peek_all()], [2, 3])
        self.assertEqual([item.payload["i"] for item in queue.drain()], [2, 3])
        self.assertEqual(len(queue), 0)

    def test_agent_queue_ceiling_keeps_newest(self):
        client, _server = LoopbackTransport().pair()
        agent = make_agent(client, queue=OfflineQueue(max_items=3))
        agent.connect()
        agent.disconnect()

        for index in range(5):
            agent.record_observation("dev.t", {"i": index})

        self.assertEqual(len(agent.queue), 3)
        self.assertEqual(agent.queue.dropped, 2)
        self.assertEqual([item.sequence for item in agent.queue.peek_all()], [3, 4, 5])

    def test_bad_max_items_rejected(self):
        with self.assertRaises(RemoteDeviceError):
            OfflineQueue(max_items=0)

    def test_enqueue_requires_pending_item(self):
        with self.assertRaises(RemoteDeviceError):
            OfflineQueue().enqueue({"kind": "request"})  # type: ignore[arg-type]


class RemoteDeviceAgentFlushFailureTests(unittest.TestCase):
    def test_flush_stops_at_first_failure_and_keeps_remainder(self):
        client, server = LoopbackTransport().pair()
        transport = FailingTransport(client, fail_after=10)
        agent = make_agent(transport)
        agent.connect()
        agent.disconnect()
        for index in range(3):
            agent.record_observation("dev.t", {"i": index})
        self.assertEqual(len(agent.queue), 3)

        new_client, new_server = LoopbackTransport().pair()
        flaky = FailingTransport(new_client, fail_after=2)
        agent.transport = flaky
        agent.connect()

        self.assertEqual(agent.flush(), 2)
        self.assertEqual(len(agent.queue), 1)
        self.assertEqual(agent.queue.peek_all()[0].sequence, 3)
        self.assertEqual(new_server.recv().payload, {"i": 0})
        self.assertEqual(new_server.recv().payload, {"i": 1})

        flaky.fail_after = 10
        agent.connect()  # reconnect before retrying the remainder
        self.assertEqual(agent.flush(), 1)
        self.assertEqual(new_server.recv().payload, {"i": 2})
        self.assertEqual(len(agent.queue), 0)


class RemoteDeviceAgentObservationTests(unittest.TestCase):
    def test_sequence_is_monotonic_and_starts_at_one(self):
        client, server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()

        agent.record_observation("dev.a", {"n": 1})
        agent.record_observation("dev.b", {"n": 2})
        agent.disconnect()
        agent.record_observation("dev.c", {"n": 3})

        first = server.recv()
        second = server.recv()
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        self.assertIsInstance(first, EventEnvelope)
        self.assertEqual(first.source_node, "dev-1")
        self.assertEqual(agent.queue.peek_all()[0].sequence, 3)
        self.assertEqual(agent.status()["sequence"], 3)

    def test_status_reports_full_state(self):
        client, _server = LoopbackTransport().pair()
        agent = make_agent(client, queue=OfflineQueue(max_items=4))
        status = agent.status()
        for key in ("device_id", "agent_id", "online", "connected", "queue", "queue_dropped", "sequence"):
            self.assertIn(key, status)
        self.assertEqual(status["device_id"], "dev-1")
        self.assertFalse(status["online"])

        agent.connect()
        status = agent.status()
        self.assertTrue(status["connected"])
        self.assertTrue(status["online"])
        self.assertEqual(status["queue"], 0)


class RemoteDeviceAgentHandleTests(unittest.TestCase):
    def test_handle_success_path(self):
        client, _server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()

        response = agent.handle(
            make_request("req-ok", capability="fs.read"),
            {"fs.read": lambda req: {"value": req.input["value"]}},
        )
        self.assertEqual(response.status, "completed")
        self.assertEqual(response.output, {"value": 1})
        self.assertIsNone(response.error)
        self.assertTrue(response.ok)
        payload = response.to_dict()
        for key in ("request_id", "status", "output", "observations", "artifacts",
                    "metrics", "event_seq", "device_id"):
            self.assertIn(key, payload)
        self.assertEqual(payload["request_id"], "req-ok")

    def test_handle_exception_path_returns_failed(self):
        client, _server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()

        def boom(request):
            raise ValueError("disk unreadable")

        response = agent.handle(make_request("req-bad", capability="fs.read"), {"fs.read": boom})
        self.assertEqual(response.status, "failed")
        self.assertFalse(response.ok)
        self.assertEqual(response.error["code"], "handler_error")
        self.assertIn("ValueError", response.error["message"])
        self.assertIn("disk unreadable", response.error["message"])

    def test_handle_unknown_capability_returns_failed(self):
        client, _server = LoopbackTransport().pair()
        agent = make_agent(client)
        agent.connect()

        response = agent.handle(make_request("req-none", capability="no.such"), {})
        self.assertEqual(response.status, "failed")
        self.assertEqual(response.error["code"], "no_handler")

    def test_local_response_to_dict_is_response_shaped(self):
        response = LocalResponse(request_id="r", status="completed", output={"k": "v"})
        payload = response.to_dict()
        self.assertEqual(set(payload), {
            "request_id", "status", "output", "observations",
            "artifacts", "metrics", "event_seq",
        })
        self.assertTrue(response.ok)


if __name__ == "__main__":
    unittest.main()
