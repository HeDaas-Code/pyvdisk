"""Contract tests for node lifecycle, heartbeat health and the topic/QoS table."""
from __future__ import annotations

import unittest

from pyvdisk.core.records import LIFECYCLE_TRANSITIONS, NODE_LIFECYCLE, NODE_TERMINAL
from pyvdisk.core.schema import lifecycle_table
from pyvdisk.protocol.lifecycle import (
    HeartbeatTracker,
    LifecycleError,
    NodeDescriptor,
    NodeHealth,
    can_transition,
    transition,
    transition_table,
)
from pyvdisk.protocol.topics import (
    TOPIC_NAMES,
    TOPIC_QOS,
    TOPICS,
    QoS,
    qos_for,
    topic_for,
    topics_for_device,
)

DEVICE_TOPICS = ("device_screen", "device_voice", "robot_pose")
REQUIRED_TOPICS = (
    "agent_events", "task_progress", "device_status", "memory_observations",
    "memory_writes", "audit", "device_screen", "device_voice", "robot_pose",
)


def make_descriptor(**overrides) -> NodeDescriptor:
    payload = dict(
        node_id="node-01",
        agent_id="agent.a1",
        node_type="robot",
        lifecycle="unconfigured",
        capabilities=["camera", "voice"],
        health=NodeHealth(status="healthy", last_heartbeat_ns=1000),
        node_version="1.2.0",
        metadata={"lan": "10.0.0.5"},
    )
    payload.update(overrides)
    return NodeDescriptor(**payload).validate()


class TransitionFunctionTest(unittest.TestCase):
    def test_every_declared_edge_is_legal(self):
        for state in NODE_LIFECYCLE:
            for target in LIFECYCLE_TRANSITIONS[state]:
                self.assertTrue(can_transition(state, target), (state, target))
                self.assertEqual(transition(state, target), target)

    def test_illegal_edges_are_rejected(self):
        for current, target in (
            ("active", "unconfigured"),
            ("unconfigured", "active"),
            ("degraded", "active"),
            ("recovering", "degraded"),
            ("inactive", "degraded"),
        ):
            if target in LIFECYCLE_TRANSITIONS[current]:
                continue
            self.assertFalse(can_transition(current, target), (current, target))
            with self.assertRaises(LifecycleError) as ctx:
                transition(current, target)
            message = str(ctx.exception)
            self.assertIn(current, message)
            self.assertIn(target, message)

    def test_finalized_is_terminal(self):
        self.assertEqual(LIFECYCLE_TRANSITIONS["finalized"], set())
        for target in NODE_LIFECYCLE:
            self.assertFalse(can_transition("finalized", target), target)
            with self.assertRaises(LifecycleError):
                transition("finalized", target)
        self.assertFalse(can_transition("finalized", "finalized"))

    def test_unknown_current_state_is_not_transitionable(self):
        self.assertFalse(can_transition("bogus", "active"))
        with self.assertRaises(LifecycleError) as ctx:
            transition("bogus", "active")
        self.assertIn("bogus", str(ctx.exception))
        self.assertIn("active", str(ctx.exception))

    def test_unknown_target_is_rejected(self):
        self.assertFalse(can_transition("active", "flying"))
        with self.assertRaises(LifecycleError):
            transition("active", "flying")


class TransitionTableTest(unittest.TestCase):
    def test_matches_core_schema(self):
        table = transition_table()
        self.assertEqual(set(table), set(NODE_LIFECYCLE))
        self.assertEqual(table, lifecycle_table())
        for state, targets in table.items():
            self.assertIsInstance(targets, list, state)
            self.assertEqual(targets, sorted(targets), state)
            self.assertTrue(set(targets) <= set(NODE_LIFECYCLE), state)
        self.assertEqual(table["finalized"], [])

    def test_table_is_a_defensive_copy(self):
        table = transition_table()
        table["active"].append("bogus")
        table["new_state"] = ["active"]
        self.assertNotIn("bogus", transition_table()["active"])
        self.assertNotIn("new_state", transition_table())


class NodeHealthTest(unittest.TestCase):
    def test_defaults_and_round_trip(self):
        health = NodeHealth()
        self.assertEqual(health.status, "unknown")
        self.assertEqual(health.consecutive_misses, 0)
        self.assertEqual(NodeHealth.from_dict(health.to_dict()), health)
        custom = NodeHealth(status="stale", last_heartbeat_ns=42, consecutive_misses=3, detail="x")
        self.assertEqual(NodeHealth.from_dict(custom.to_dict()), custom)

    def test_validation(self):
        with self.assertRaises(LifecycleError):
            NodeHealth(status="dead").validate()
        with self.assertRaises(LifecycleError):
            NodeHealth(consecutive_misses=-1).validate()
        with self.assertRaises(LifecycleError):
            NodeHealth.from_dict({"status": "healthy", "extra": 1})


class NodeDescriptorTest(unittest.TestCase):
    def test_round_trip_preserves_every_field(self):
        desc = make_descriptor(lifecycle="active", capabilities=["screen", "pose"])
        restored = NodeDescriptor.from_dict(desc.to_dict())
        self.assertEqual(restored, desc)
        self.assertEqual(restored.capabilities, ["screen", "pose"])
        self.assertEqual(restored.health.status, "healthy")
        self.assertEqual(restored.metadata, {"lan": "10.0.0.5"})

    def test_round_trip_from_plain_dict_payload(self):
        desc = NodeDescriptor.from_dict({
            "node_id": "node-02",
            "agent_id": "agent.a2",
            "node_type": "phone",
            "lifecycle": "inactive",
            "capabilities": [],
            "health": {"status": "unknown", "last_heartbeat_ns": 0,
                       "consecutive_misses": 0, "detail": ""},
            "node_version": "1.0.0",
            "metadata": {},
        })
        self.assertEqual(desc.lifecycle, "inactive")
        self.assertIsInstance(desc.health, NodeHealth)

    def test_validation_rejects_bad_descriptors(self):
        for overrides in (
            {"node_id": ""},
            {"agent_id": "  "},
            {"node_type": ""},
            {"node_version": ""},
            {"lifecycle": "bogus"},
            {"capabilities": [""]},
            {"health": "healthy"},
        ):
            with self.assertRaises(LifecycleError, msg=overrides):
                make_descriptor(**overrides)
        with self.assertRaises(LifecycleError):
            NodeDescriptor.from_dict({"node_id": "n", "agent_id": "a",
                                      "node_type": "t", "unknown": 1})

    def test_transition_returns_new_descriptor(self):
        desc = make_descriptor(lifecycle="unconfigured")
        active = desc.transition("inactive")
        self.assertIsNot(active, desc)
        self.assertEqual(desc.lifecycle, "unconfigured")
        self.assertEqual(active.lifecycle, "inactive")
        self.assertTrue(desc.can_transition("inactive"))
        self.assertFalse(desc.can_transition("active"))

    def test_transition_to_illegal_target_raises(self):
        desc = make_descriptor(lifecycle="active")
        with self.assertRaises(LifecycleError) as ctx:
            desc.transition("unconfigured")
        self.assertIn("active", str(ctx.exception))
        self.assertIn("unconfigured", str(ctx.exception))

    def test_terminal_descriptor_cannot_move(self):
        desc = make_descriptor(lifecycle="finalized")
        self.assertTrue(desc.terminal)
        with self.assertRaises(LifecycleError):
            desc.transition("active")


class HeartbeatTrackerTest(unittest.TestCase):
    def setUp(self):
        self.timeout = 1_000_000_000
        self.tracker = HeartbeatTracker(timeout_ns=self.timeout, miss_threshold=3)

    def test_unknown_node_reports_unknown(self):
        health = self.tracker.check("ghost", now_ns=10)
        self.assertEqual(health.status, "unknown")
        self.assertEqual(health.consecutive_misses, 0)
        self.assertNotIn("ghost", self.tracker.nodes())

    def test_observe_makes_node_healthy(self):
        health = self.tracker.observe("n1", now_ns=100)
        self.assertEqual(health.status, "healthy")
        self.assertEqual(health.last_heartbeat_ns, 100)
        self.assertEqual(self.tracker.check("n1", now_ns=100 + self.timeout), health.status == "healthy" and health)

    def test_timeout_marks_stale_and_counts_misses(self):
        self.tracker.observe("n1", now_ns=0)
        late = self.timeout + 1
        first = self.tracker.check("n1", now_ns=late)
        self.assertEqual(first.status, "stale")
        self.assertEqual(first.consecutive_misses, 1)
        self.assertIn("timeout", first.detail)
        second = self.tracker.check("n1", now_ns=late)
        self.assertEqual(second.consecutive_misses, 2)

    def test_exact_timeout_boundary_is_still_healthy(self):
        self.tracker.observe("n1", now_ns=0)
        health = self.tracker.check("n1", now_ns=self.timeout)
        self.assertEqual(health.status, "healthy")
        self.assertEqual(health.consecutive_misses, 0)

    def test_heartbeat_recovers_and_resets_misses(self):
        self.tracker.observe("n1", now_ns=0)
        for _ in range(3):
            self.tracker.check("n1", now_ns=self.timeout * 10)
        self.assertEqual(self.tracker.check("n1", now_ns=self.timeout * 10).consecutive_misses, 4)
        self.tracker.observe("n1", now_ns=self.timeout * 10 + 5)
        recovered = self.tracker.check("n1", now_ns=self.timeout * 10 + 6)
        self.assertEqual(recovered.status, "healthy")
        self.assertEqual(recovered.consecutive_misses, 0)
        self.assertEqual(recovered.detail, "")

    def test_suggest_lifecycle_degraded_after_threshold(self):
        self.tracker.observe("n1", now_ns=0)
        now = self.timeout * 5
        self.assertEqual(self.tracker.suggest_lifecycle("n1", "active", now_ns=now), "active")
        self.assertEqual(self.tracker.suggest_lifecycle("n1", "active", now_ns=now), "active")
        self.assertEqual(self.tracker.suggest_lifecycle("n1", "active", now_ns=now), "degraded")

    def test_suggest_lifecycle_promotes_on_health(self):
        self.tracker.observe("n1", now_ns=0)
        self.assertEqual(
            self.tracker.suggest_lifecycle("n1", "degraded", now_ns=10), "active")
        self.assertEqual(
            self.tracker.suggest_lifecycle("n1", "recovering", now_ns=10), "active")

    def test_suggest_lifecycle_leaves_other_states_alone(self):
        self.tracker.observe("n1", now_ns=0)
        starved = self.timeout * 100
        self.assertEqual(
            self.tracker.suggest_lifecycle("n1", "degraded", now_ns=starved), "degraded")
        for state in ("unconfigured", "inactive", "finalized"):
            self.assertEqual(
                self.tracker.suggest_lifecycle("n1", state, now_ns=starved), state)

    def test_default_now_is_wall_clock(self):
        health = self.tracker.observe("n1")
        self.assertGreater(health.last_heartbeat_ns, 0)
        self.assertEqual(self.tracker.check("n1").status, "healthy")

    def test_forget_and_nodes(self):
        self.tracker.observe("a", now_ns=1)
        self.tracker.observe("b", now_ns=1)
        self.assertEqual(self.tracker.nodes(), ["a", "b"])
        self.tracker.forget("a")
        self.assertEqual(self.tracker.nodes(), ["b"])
        self.tracker.forget("missing")
        self.assertEqual(self.tracker.nodes(), ["b"])

    def test_constructor_validation(self):
        with self.assertRaises(LifecycleError):
            HeartbeatTracker(timeout_ns=0)
        with self.assertRaises(LifecycleError):
            HeartbeatTracker(miss_threshold=0)


class TopicTableTest(unittest.TestCase):
    def test_required_topics_present(self):
        for name in REQUIRED_TOPICS:
            self.assertIn(name, TOPICS, name)
            self.assertIn(name, TOPIC_QOS, name)
            self.assertIn(name, TOPIC_NAMES)
        self.assertEqual(topic_for("agent_events"), "/agent/events")
        self.assertEqual(topic_for("task_progress"), "/agent/task/progress")
        self.assertEqual(topic_for("device_status"), "/device/status")

    def test_paths_are_well_formed(self):
        for name, path in TOPICS.items():
            self.assertTrue(path.startswith("/"), (name, path))
            self.assertNotIn(" ", path, name)
            self.assertNotIn("\t", path, name)
            self.assertNotIn("//", path, name)
            self.assertEqual(path, path.strip(), name)
            if not path.endswith("/"):
                self.assertNotEqual(path, "/", name)

    def test_qos_contract(self):
        for name in ("agent_events", "memory_writes", "audit"):
            qos = qos_for(name)
            self.assertTrue(qos.reliable, name)
            self.assertTrue(qos.durable, name)
            self.assertTrue(qos.ordered, name)
            self.assertTrue(qos.replayable, name)

        progress = qos_for("task_progress")
        self.assertTrue(progress.reliable)
        self.assertTrue(progress.ordered)
        self.assertTrue(progress.replayable)
        self.assertFalse(progress.durable)

        status = qos_for("device_status")
        self.assertFalse(status.reliable)
        self.assertTrue(status.bounded)
        self.assertEqual(status.max_queue, 8)

        for name in ("device_screen", "robot_pose"):
            qos = qos_for(name)
            self.assertFalse(qos.reliable, name)
            self.assertTrue(qos.bounded, name)
            self.assertEqual(qos.max_queue, 4, name)

        voice = qos_for("device_voice")
        self.assertFalse(voice.reliable)
        self.assertTrue(voice.bounded)
        self.assertGreaterEqual(voice.max_queue, 1)

    def test_unknown_topic_raises_key_error(self):
        with self.assertRaises(KeyError):
            topic_for("no_such_topic")
        with self.assertRaises(KeyError):
            qos_for("no_such_topic")

    def test_qos_is_frozen(self):
        qos = qos_for("agent_events")
        with self.assertRaises(Exception):
            qos.reliable = False  # type: ignore[misc]
        self.assertTrue(QoS(reliable=True, max_queue=2).reliable)
        self.assertTrue(QoS().best_effort)
        with self.assertRaises(ValueError):
            QoS(max_queue=0)

    def test_topics_for_device_substitutes_placeholder(self):
        mapping = topics_for_device("dev-42")
        self.assertEqual(set(mapping), set(TOPICS))
        self.assertEqual(mapping["device_screen"], "/device/dev-42/screen")
        self.assertEqual(mapping["device_voice"], "/device/dev-42/voice")
        self.assertEqual(mapping["robot_pose"], "/robot/dev-42/pose")
        self.assertEqual(mapping["agent_events"], "/agent/events")
        self.assertNotIn("{device_id}", "".join(mapping.values()))
        self.assertNotIn("dev-42", TOPICS["device_screen"])

    def test_topics_for_device_rejects_bad_ids(self):
        for bad in ("", "  ", "a/b", "a b"):
            with self.assertRaises(ValueError):
                topics_for_device(bad)


if __name__ == "__main__":
    unittest.main()
