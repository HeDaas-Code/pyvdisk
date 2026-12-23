"""Wire contract for Agent Core envelopes: round-trip, validation, dedupe."""
from __future__ import annotations

import json
import unittest

from pyvdisk.core.records import SCHEMA_VERSION
from pyvdisk.protocol.envelopes import (
    ActionFeedback,
    ActionResult,
    ActionGoal,
    DedupeWindow,
    EnvelopeError,
    EventEnvelope,
    RequestEnvelope,
    ResponseEnvelope,
    make_event,
    make_request,
    next_sequence,
)


def _event(**kw):
    base = dict(
        event_id="evt-1",
        sequence=7,
        topic="core.task",
        type="task.planned",
        source_node="node-a",
        agent_id="agent-1",
        device_id="dev-1",
        task_id="task-1",
        step_id="step-1",
        causation_id="evt-0",
        timestamp_ns=1_700_000_000_000_000_000,
        payload={"steps": 3, "note": "计划已生成"},
    )
    base.update(kw)
    return EventEnvelope(**base)


def _request(**kw):
    base = dict(
        request_id="req-1",
        capability="fs.read",
        agent_id="agent-1",
        device_id="dev-1",
        task_id="task-1",
        step_id="step-1",
        run_id="run-1",
        input={"path": "/a.txt"},
        context_version=4,
        deadline_ns=1_700_000_010_000_000_000,
        idempotency_key="idem-1",
    )
    base.update(kw)
    return RequestEnvelope(**base)


def _response(**kw):
    base = dict(
        request_id="req-1",
        status="completed",
        output={"bytes": 12},
        observations=[{"kind": "io", "ms": 3}],
        artifacts=["/a.txt"],
        error=None,
        metrics={"latency_ms": 3},
        event_seq=9,
        device_id="dev-1",
    )
    base.update(kw)
    return ResponseEnvelope(**base)


class TestEventEnvelope(unittest.TestCase):
    def test_dict_round_trip_is_identity(self):
        event = _event().validate()
        again = EventEnvelope.from_dict(event.to_dict())
        self.assertEqual(again, event)
        self.assertEqual(again.to_dict(), event.to_dict())

    def test_wire_round_trip_is_identity(self):
        event = _event().validate()
        blob = event.wire()
        self.assertIsInstance(blob, bytes)
        self.assertEqual(EventEnvelope.unwire(blob), event)

    def test_wire_is_canonical_compact_json(self):
        event = _event().validate()
        blob = event.wire()
        self.assertNotIn(b" ", blob)
        self.assertNotIn(b"\n", blob)
        text = blob.decode("utf-8")
        # sort_keys: schema_version sorts before sequence/timestamp_ns keys
        self.assertTrue(text.startswith('{"agent_id"'))
        self.assertEqual(json.dumps(json.loads(text), separators=(",", ":"), sort_keys=True), text)

    def test_optional_fields_are_omitted_not_null(self):
        event = _event(device_id=None, causation_id=None).validate()
        data = event.to_dict()
        self.assertNotIn("device_id", data)
        self.assertNotIn("causation_id", data)
        self.assertNotIn(b"null", event.wire())
        self.assertEqual(EventEnvelope.from_dict(data), event)

    def test_missing_required_field_raises(self):
        with self.assertRaises(EnvelopeError) as ctx:
            EventEnvelope(event_id="", sequence=1, topic="t", type="ty",
                          source_node="n", agent_id="a").validate()
        self.assertIn("event_id", str(ctx.exception))

    def test_missing_required_field_via_unwire_raises(self):
        blob = b'{"event_id":"e","sequence":1,"topic":"t","type":"ty","source_node":"n"}'
        with self.assertRaises(EnvelopeError) as ctx:
            EventEnvelope.unwire(blob)
        self.assertIn("agent_id", str(ctx.exception))

    def test_negative_sequence_raises(self):
        with self.assertRaises(EnvelopeError):
            _event(sequence=-1).validate()

    def test_bad_payload_type_raises(self):
        with self.assertRaises(EnvelopeError):
            _event(payload=["not", "an", "object"]).validate()

    def test_unknown_field_raises(self):
        with self.assertRaises(EnvelopeError) as ctx:
            EventEnvelope.from_dict({"event_id": "e", "bogus": 1})
        self.assertIn("bogus", str(ctx.exception))

    def test_schema_version_defaults(self):
        self.assertEqual(_event().schema_version, SCHEMA_VERSION)


class TestRequestEnvelope(unittest.TestCase):
    def test_dict_round_trip(self):
        request = _request().validate()
        self.assertEqual(RequestEnvelope.from_dict(request.to_dict()), request)

    def test_wire_round_trip(self):
        request = _request().validate()
        self.assertEqual(RequestEnvelope.unwire(request.wire()), request)

    def test_unwire_rejects_non_json(self):
        with self.assertRaises(EnvelopeError):
            RequestEnvelope.unwire(b"not json at all")

    def test_unwire_rejects_non_object(self):
        with self.assertRaises(EnvelopeError):
            RequestEnvelope.unwire(b'["request_id"]')

    def test_unwire_rejects_bad_utf8(self):
        with self.assertRaises(EnvelopeError):
            RequestEnvelope.unwire(b"\xff\xfe\x00")

    def test_expired_before_and_after_deadline(self):
        request = _request(deadline_ns=1000).validate()
        self.assertFalse(request.expired(now_ns=999))
        self.assertFalse(request.expired(now_ns=1000 - 1))
        self.assertTrue(request.expired(now_ns=1000))
        self.assertTrue(request.expired(now_ns=1001))

    def test_no_deadline_never_expires(self):
        request = _request(deadline_ns=None).validate()
        self.assertFalse(request.expired(now_ns=2 ** 62))

    def test_expired_uses_wall_clock_when_now_omitted(self):
        request = _request(deadline_ns=1).validate()
        self.assertTrue(request.expired())
        request = _request(deadline_ns=2 ** 62).validate()
        self.assertFalse(request.expired())

    def test_missing_capability_raises(self):
        with self.assertRaises(EnvelopeError) as ctx:
            _request(capability="").validate()
        self.assertIn("capability", str(ctx.exception))

    def test_negative_context_version_raises(self):
        with self.assertRaises(EnvelopeError):
            _request(context_version=-1).validate()


class TestResponseEnvelope(unittest.TestCase):
    def test_dict_round_trip(self):
        response = _response().validate()
        self.assertEqual(ResponseEnvelope.from_dict(response.to_dict()), response)

    def test_wire_round_trip(self):
        response = _response().validate()
        self.assertEqual(ResponseEnvelope.unwire(response.wire()), response)

    def test_ok_property(self):
        self.assertTrue(_response().ok)
        for status in ("failed", "cancelled", "rejected"):
            self.assertFalse(_response(status=status).validate().ok)

    def test_status_out_of_range_raises(self):
        with self.assertRaises(EnvelopeError) as ctx:
            _response(status="success").validate()
        self.assertIn("status", str(ctx.exception))

    def test_missing_request_id_raises(self):
        with self.assertRaises(EnvelopeError):
            _response(request_id="").validate()

    def test_bad_artifacts_type_raises(self):
        with self.assertRaises(EnvelopeError):
            _response(artifacts=[1, 2]).validate()

    def test_bad_observations_type_raises(self):
        with self.assertRaises(EnvelopeError):
            _response(observations=["flat"]).validate()

    def test_ok_response_factory(self):
        response = ResponseEnvelope.ok_response("req-9", output={"v": 1}, event_seq=3)
        self.assertEqual(response.status, "completed")
        self.assertTrue(response.ok)
        self.assertEqual(response.output, {"v": 1})
        self.assertEqual(response.observations, [])
        self.assertEqual(response.artifacts, [])
        self.assertIsNone(response.error)
        self.assertEqual(response.event_seq, 3)
        self.assertEqual(ResponseEnvelope.unwire(response.wire()), response)

    def test_failed_response_structure(self):
        response = ResponseEnvelope.failed_response(
            "req-9", "E_TIMEOUT", "device did not answer in time",
            details={"deadline_ns": 123}, event_seq=4, metrics={"ms": 500},
        )
        self.assertEqual(response.status, "failed")
        self.assertFalse(response.ok)
        self.assertEqual(
            response.error,
            {
                "code": "E_TIMEOUT",
                "message": "device did not answer in time",
                "details": {"deadline_ns": 123},
            },
        )
        self.assertEqual(response.metrics, {"ms": 500})
        self.assertEqual(ResponseEnvelope.unwire(response.wire()), response)

    def test_rejected_response_structure(self):
        response = ResponseEnvelope.rejected_response("req-9", "capability unavailable")
        self.assertEqual(response.status, "rejected")
        self.assertFalse(response.ok)
        self.assertEqual(
            response.error, {"code": "rejected", "message": "capability unavailable"}
        )
        custom = ResponseEnvelope.rejected_response(
            "req-10", "stale context", code="E_STALE_CONTEXT"
        )
        self.assertEqual(custom.error["code"], "E_STALE_CONTEXT")
        self.assertEqual(ResponseEnvelope.unwire(custom.wire()), custom)

    def test_failed_response_requires_valid_inputs(self):
        with self.assertRaises(EnvelopeError):
            ResponseEnvelope.failed_response("", "E", "boom")


class TestActionTriad(unittest.TestCase):
    def test_goal_round_trip_and_required_fields(self):
        goal = ActionGoal(
            goal_id="goal-1", action="navigate", agent_id="agent-1",
            task_id="task-1", step_id="step-1", target_device="dev-1",
            input={"x": 1, "y": 2}, deadline_ns=42,
        ).validate()
        self.assertEqual(ActionGoal.from_dict(goal.to_dict()), goal)
        self.assertFalse(goal.expired(now_ns=41))
        self.assertTrue(goal.expired(now_ns=42))
        with self.assertRaises(EnvelopeError):
            ActionGoal(goal_id="", action="navigate", agent_id="a").validate()

    def test_feedback_progress_bounds(self):
        feedback = ActionFeedback(
            goal_id="goal-1", status="running", progress=0.5, checkpoint="cp-2", message="half"
        ).validate()
        self.assertEqual(ActionFeedback.from_dict(feedback.to_dict()), feedback)
        self.assertEqual(feedback.progress, 0.5)
        for bad in (-0.01, 1.01):
            with self.assertRaises(EnvelopeError):
                ActionFeedback(goal_id="g", status="running", progress=bad).validate()

    def test_result_status_and_error_requirement(self):
        result = ActionResult(goal_id="goal-1", status="succeeded", result={"ok": 1}).validate()
        self.assertTrue(result.ok)
        self.assertEqual(ActionResult.from_dict(result.to_dict()), result)
        with self.assertRaises(EnvelopeError):
            ActionResult(goal_id="g", status="done").validate()
        with self.assertRaises(EnvelopeError):
            ActionResult(goal_id="g", status="failed").validate()
        failed = ActionResult(
            goal_id="g", status="failed", error={"code": "E", "message": "m"}
        ).validate()
        self.assertFalse(failed.ok)


class TestFactories(unittest.TestCase):
    def test_make_event_fills_id_and_timestamp(self):
        event = make_event(
            "core.task", "task.planned", "node-a", "agent-1", {"n": 1},
            sequence=3, device_id="dev-1", causation_id="evt-0",
        )
        self.assertTrue(event.event_id.startswith("evt-"))
        self.assertGreater(event.timestamp_ns, 0)
        self.assertEqual(event.sequence, 3)
        self.assertEqual(event.payload, {"n": 1})
        self.assertEqual(event.device_id, "dev-1")
        self.assertEqual(EventEnvelope.unwire(event.wire()), event)

    def test_make_event_defaults(self):
        event = make_event("t", "ty", "n", "a")
        self.assertEqual(event.payload, {})
        self.assertEqual(event.sequence, 0)
        self.assertIsNone(event.task_id)

    def test_make_event_rejects_typo_kwargs(self):
        with self.assertRaises(EnvelopeError) as ctx:
            make_event("t", "ty", "n", "a", sequence=0, devce_id="x")
        self.assertIn("devce_id", str(ctx.exception))

    def test_make_request_defaults_and_validate(self):
        request = make_request("fs.read", "agent-1", {"path": "/a"})
        self.assertTrue(request.request_id.startswith("req-"))
        self.assertEqual(request.input, {"path": "/a"})
        self.assertEqual(request.context_version, 0)
        self.assertIsNone(request.deadline_ns)
        self.assertIsNone(request.idempotency_key)
        self.assertEqual(RequestEnvelope.unwire(request.wire()), request)

    def test_make_request_passes_through_ids(self):
        request = make_request(
            "fs.write", "agent-1", {"path": "/b"},
            task_id="task-1", step_id="step-1", run_id="run-1",
            context_version=2, deadline_ns=10, idempotency_key="k",
        )
        self.assertEqual(request.task_id, "task-1")
        self.assertEqual(request.run_id, "run-1")
        self.assertEqual(request.context_version, 2)
        self.assertTrue(request.expired(now_ns=10))

    def test_make_request_rejects_unknown_kwarg(self):
        with self.assertRaises(EnvelopeError):
            make_request("c", "a", idempotencykey="typo")

    def test_next_sequence_is_monotonic(self):
        current = -1
        seen = []
        for _ in range(5):
            current = next_sequence(current)
            seen.append(current)
        self.assertEqual(seen, [0, 1, 2, 3, 4])
        self.assertTrue(all(b > a for a, b in zip(seen, seen[1:])))
        self.assertEqual(next_sequence(0), 1)
        with self.assertRaises(EnvelopeError):
            next_sequence("7")


class TestDedupeWindow(unittest.TestCase):
    def test_first_true_duplicate_false(self):
        window = DedupeWindow()
        self.assertTrue(window.add("k1"))
        self.assertFalse(window.add("k1"))
        self.assertTrue(window.add("k2"))
        self.assertEqual(len(window), 2)

    def test_seen_does_not_record(self):
        window = DedupeWindow()
        self.assertFalse(window.seen("k1"))
        self.assertEqual(len(window), 0)
        window.add("k1")
        self.assertTrue(window.seen("k1"))

    def test_contains(self):
        window = DedupeWindow(capacity=2)
        window.add("a")
        self.assertIn("a", window)
        self.assertNotIn("b", window)

    def test_capacity_evicts_oldest_first(self):
        window = DedupeWindow(capacity=2)
        self.assertTrue(window.add("a"))
        self.assertTrue(window.add("b"))
        self.assertTrue(window.add("c"))
        self.assertEqual(len(window), 2)
        self.assertNotIn("a", window)
        self.assertIn("b", window)
        self.assertIn("c", window)
        # an evicted key is new again
        self.assertTrue(window.add("a"))
        self.assertNotIn("b", window)

    def test_capacity_must_be_positive(self):
        with self.assertRaises(EnvelopeError):
            DedupeWindow(capacity=0)
        with self.assertRaises(EnvelopeError):
            DedupeWindow(capacity="4096")

    def test_repr_reports_size(self):
        window = DedupeWindow(capacity=8)
        window.add("a")
        self.assertIn("size=1", repr(window))


if __name__ == "__main__":
    unittest.main()
