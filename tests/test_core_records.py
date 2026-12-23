"""Contract tests for the Agent Core object model (pyvdisk.core.records).

These pin the invariants every other Agent Core module relies on: versioned
records, lifecycle/state transitions, task graph integrity and provenance.
"""
import unittest

from pyvdisk.core import schema
from pyvdisk.core.records import (
    LIFECYCLE_TRANSITIONS,
    TASK_STATES,
    TASK_TRANSITIONS,
    AgentIdentity,
    DeviceRecord,
    IntentState,
    MemoryRecord,
    PersonaState,
    RunAttempt,
    SchemaError,
    TaskRecord,
    TaskStep,
    _has_cycle,
    new_id,
)


class AgentIdentityTests(unittest.TestCase):
    def test_create_populates_identity_and_continuity(self):
        ident = AgentIdentity.create("Echo")
        self.assertTrue(ident.agent_id.startswith("agent."))
        self.assertTrue(ident.continuity_id.startswith("continuity-"))
        self.assertEqual(ident.display_name, "Echo")
        self.assertEqual(ident.version, 1)
        self.assertEqual(ident.schema_version, schema.SCHEMA_VERSION)

    def test_roundtrip_is_lossless(self):
        ident = AgentIdentity.create("Echo", agent_id="agent.fixed")
        self.assertEqual(AgentIdentity.from_dict(ident.to_dict()), ident)

    def test_unknown_field_is_rejected(self):
        payload = AgentIdentity.create("Echo").to_dict()
        payload["surprise"] = 1
        with self.assertRaises(SchemaError):
            AgentIdentity.from_dict(payload)

    def test_blank_display_name_is_rejected(self):
        with self.assertRaises(SchemaError):
            AgentIdentity.create("   ")


class PersonaTests(unittest.TestCase):
    def setUp(self):
        self.persona = PersonaState(agent_id="agent.echo", values=["accuracy"])

    def test_bump_increments_version_and_records_source(self):
        nxt = self.persona.bump("evt-1", detail_level="low")
        self.assertEqual(nxt.version, 2)
        self.assertEqual(nxt.detail_level, "low")
        self.assertEqual(nxt.source_event, "evt-1")
        self.assertEqual(self.persona.version, 1, "bump must not mutate the original")

    def test_bump_rejects_unknown_field(self):
        with self.assertRaises(SchemaError):
            self.persona.bump("evt-1", nickname="x")

    def test_invalid_style_is_rejected(self):
        with self.assertRaises(SchemaError):
            PersonaState(agent_id="agent.echo", style="sarcastic").validate()


class IntentTests(unittest.TestCase):
    def test_priority_bounds(self):
        with self.assertRaises(SchemaError):
            IntentState(agent_id="agent.echo", goal="g", priority=101).validate()

    def test_goal_required(self):
        with self.assertRaises(SchemaError):
            IntentState(agent_id="agent.echo", goal="").validate()


class DeviceRecordTests(unittest.TestCase):
    def device(self, lifecycle="inactive"):
        return DeviceRecord(
            device_id="device.desktop.main",
            agent_id="agent.echo",
            device_type="desktop",
            lifecycle=lifecycle,
            capabilities=["file.read"],
        )

    def test_activation_path(self):
        record = self.device().transition("active")
        self.assertEqual(record.lifecycle, "active")
        self.assertEqual(record.version, 2)

    def test_cannot_skip_states(self):
        with self.assertRaises(SchemaError):
            self.device().transition("recovering")

    def test_finalized_is_terminal(self):
        for target in LIFECYCLE_TRANSITIONS["finalized"]:
            self.fail("finalized must have no outgoing transition: %s" % target)
        with self.assertRaises(SchemaError):
            self.device("finalized").transition("active")

    def test_degraded_recovery_cycle(self):
        record = self.device("active").transition("degraded").transition("recovering")
        self.assertEqual(record.transition("active").lifecycle, "active")

    def test_negative_cursor_rejected(self):
        with self.assertRaises(SchemaError):
            DeviceRecord(device_id="d", agent_id="a", device_type="t",
                         lifecycle="inactive", capabilities=[], last_event_seq=-1).validate()


class MemoryRecordTests(unittest.TestCase):
    def memory(self, **kw):
        payload = dict(
            agent_id="agent.echo",
            subject="user",
            predicate="prefers",
            object="compact_tables",
            content="用户偏好紧凑表格。",
            source_event="evt-1",
            source_device="device.mobile.phone",
        )
        payload.update(kw)
        return MemoryRecord(**payload)

    def test_valid_record_and_key(self):
        record = self.memory().validate()
        self.assertEqual(record.key(), "user|prefers|compact_tables")
        self.assertTrue(record.active)

    def test_confidence_bounds(self):
        with self.assertRaises(SchemaError):
            self.memory(confidence=1.5).validate()

    def test_validity_window_ordering(self):
        with self.assertRaises(SchemaError):
            self.memory(valid_from_ns=10, valid_to_ns=5).validate()

    def test_superseded_record_is_inactive(self):
        record = self.memory()
        record.superseded_by = "mem-next"
        self.assertFalse(record.active)

    def test_expired_record_is_inactive(self):
        record = self.memory(valid_from_ns=1, valid_to_ns=2)
        self.assertFalse(record.active)

    def test_invalid_type_rejected(self):
        with self.assertRaises(SchemaError):
            self.memory(type="rumour").validate()


class TaskGraphTests(unittest.TestCase):
    def task(self, steps, status="created"):
        return TaskRecord(agent_id="agent.echo", goal="读桌面报告", steps=steps, status=status)

    def test_ready_steps_respect_dependencies(self):
        steps = [
            TaskStep(step_id="s1", capability="file.read"),
            TaskStep(step_id="s2", capability="file.read", depends_on=["s1"]),
            TaskStep(step_id="s3", capability="artifact.create", depends_on=["s2"]),
        ]
        task = self.task(steps).validate()
        self.assertEqual([s.step_id for s in task.ready_steps()], ["s1"])

    def test_ready_steps_advance_after_success(self):
        steps = [
            TaskStep(step_id="s1", capability="file.read", status="succeeded"),
            TaskStep(step_id="s2", capability="artifact.create", depends_on=["s1"]),
        ]
        task = self.task(steps).validate()
        self.assertEqual([s.step_id for s in task.ready_steps()], ["s2"])

    def test_dependency_on_unknown_step_rejected(self):
        with self.assertRaises(SchemaError):
            self.task([TaskStep(step_id="s1", capability="x", depends_on=["nope"])]).validate()

    def test_duplicate_step_ids_rejected(self):
        with self.assertRaises(SchemaError):
            self.task([
                TaskStep(step_id="s1", capability="x"),
                TaskStep(step_id="s1", capability="y"),
            ]).validate()

    def test_cycle_detection(self):
        steps = [
            TaskStep(step_id="a", capability="x", depends_on=["b"]),
            TaskStep(step_id="b", capability="y", depends_on=["a"]),
        ]
        self.assertTrue(_has_cycle(steps))
        with self.assertRaises(SchemaError):
            self.task(steps).validate()

    def test_transitions_follow_table(self):
        task = self.task([TaskStep(step_id="s1", capability="x")]).validate()
        self.assertEqual(task.transition("planned").status, "planned")
        with self.assertRaises(SchemaError):
            task.transition("completed")

    def test_terminal_states_have_no_outgoing_transitions(self):
        # completed/cancelled are hard terminals; failed keeps one escape hatch
        # ("recovering") so an operator or the recovery loop can re-drive it.
        self.assertEqual(TASK_TRANSITIONS["completed"], set())
        self.assertEqual(TASK_TRANSITIONS["cancelled"], set())
        self.assertEqual(TASK_TRANSITIONS["failed"], {"recovering"})

    def test_failed_can_recover_but_completed_cannot(self):
        steps = [TaskStep(step_id="s1", capability="x")]
        failed = self.task(steps, status="failed")
        self.assertEqual(failed.transition("recovering").status, "recovering")
        completed = self.task(steps, status="completed")
        with self.assertRaises(SchemaError):
            completed.transition("recovering")

    def test_with_step_bumps_version(self):
        task = self.task([TaskStep(step_id="s1", capability="x")]).validate()
        updated = task.with_step(TaskStep(step_id="s1", capability="x", status="succeeded"))
        self.assertEqual(updated.version, 2)
        self.assertEqual(task.step("s1").status, "pending")

    def test_with_step_unknown_id(self):
        with self.assertRaises(KeyError):
            self.task([TaskStep(step_id="s1", capability="x")]).with_step(
                TaskStep(step_id="nope", capability="x"))

    def test_nested_steps_roundtrip(self):
        task = self.task([
            TaskStep(step_id="s1", capability="file.read", input={"path": "/a"}),
            TaskStep(step_id="s2", capability="x", depends_on=["s1"]),
        ]).validate()
        clone = TaskRecord.from_dict(task.to_dict())
        self.assertEqual(clone, task)
        self.assertIsInstance(clone.steps[0], TaskStep)

    def test_all_states_covered_by_transition_table(self):
        self.assertEqual(set(TASK_TRANSITIONS), set(TASK_STATES))


class RunAttemptTests(unittest.TestCase):
    def test_defaults_are_valid(self):
        run = RunAttempt(task_id="task-1", step_id="s1").validate()
        self.assertEqual(run.status, "pending")
        self.assertTrue(run.run_id.startswith("run-"))

    def test_invalid_status_rejected(self):
        with self.assertRaises(SchemaError):
            RunAttempt(task_id="t", step_id="s", status="exploded").validate()

    def test_feedback_and_attempt(self):
        run = RunAttempt(task_id="t", step_id="s", attempt=2,
                         feedback=[{"progress": 0.5, "message": "half"}])
        self.assertEqual(run.validate().attempt, 2)
        self.assertEqual(run.feedback[0]["progress"], 0.5)


class SchemaIntegrationTests(unittest.TestCase):
    def test_every_record_validates_against_its_schema(self):
        ident = AgentIdentity.create("Echo")
        samples = {
            "agent_identity": ident.to_dict(),
            "persona_state": PersonaState(agent_id=ident.agent_id).to_dict(),
            "intent_state": IntentState(agent_id=ident.agent_id, goal="收集数据").to_dict(),
            "device_record": DeviceRecord(
                device_id="device.desktop.main", agent_id=ident.agent_id,
                device_type="desktop", lifecycle="inactive", capabilities=["file.read"]).to_dict(),
            "memory_record": MemoryRecord(
                agent_id=ident.agent_id, subject="user", predicate="prefers",
                object="compact_tables", content="偏好紧凑表格").to_dict(),
            "task_record": TaskRecord(
                agent_id=ident.agent_id, goal="g",
                steps=[TaskStep(step_id="s1", capability="file.read")]).to_dict(),
            "run_attempt": RunAttempt(task_id="task-1", step_id="s1").to_dict(),
        }
        for name, payload in samples.items():
            self.assertEqual(schema.validate_named(name, payload), [], name)

    def test_unknown_named_schema(self):
        with self.assertRaises(KeyError):
            schema.validate_named("nope", {})

    def test_lifecycle_table_matches_records(self):
        table = schema.lifecycle_table()
        self.assertEqual(set(table), set(LIFECYCLE_TRANSITIONS))
        for state, targets in table.items():
            self.assertEqual(targets, sorted(LIFECYCLE_TRANSITIONS[state]))

    def test_new_id_is_unique_and_prefixed(self):
        ids = {new_id("task") for _ in range(200)}
        self.assertEqual(len(ids), 200)
        self.assertTrue(all(i.startswith("task-") for i in ids))

    def test_optional_none_is_not_a_type_error(self):
        payload = TaskStep(step_id="s1", capability="file.read").to_dict()
        self.assertIsNone(payload["target_device"])
        self.assertEqual(schema.validate_named("task_step", payload), [])

    def test_required_missing_field_reported(self):
        errors = schema.validate_named("memory_record", {"agent_id": "a"})
        self.assertTrue(any("subject: required" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
