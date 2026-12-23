"""Contract tests for the machine-checkable Agent Core schemas."""
import unittest

from pyvdisk.core.records import (
    AgentIdentity,
    DeviceRecord,
    IntentState,
    LIFECYCLE_TRANSITIONS,
    PersonaState,
    RunAttempt,
    SCHEMA_VERSION,
    TaskStep,
    TaskRecord,
)
from pyvdisk.core.schema import SCHEMAS, lifecycle_table, schema_version, validate, validate_named


def _valid_identity():
    return {
        "schema_version": SCHEMA_VERSION,
        "agent_id": "agent.deadbeef",
        "continuity_id": "continuity-1",
        "display_name": "Ada",
        "created_at_ns": 1,
        "updated_at_ns": 2,
        "version": 1,
        "persona_ref": "/.core/persona.json",
        "source": "agent.core",
    }


class SchemaValidityTests(unittest.TestCase):
    def test_real_record_dicts_validate_clean(self):
        cases = [
            ("agent_identity", _valid_identity()),
            ("persona_state", PersonaState(agent_id="agent.x").to_dict()),
            ("intent_state", IntentState(agent_id="agent.x", goal="ship").to_dict()),
            ("device_record", DeviceRecord(device_id="dev-1", agent_id="agent.x").to_dict()),
            ("task_record", TaskRecord(agent_id="agent.x", goal="g").to_dict()),
            ("run_attempt", RunAttempt(task_id="task-1", step_id="step-1").to_dict()),
            ("task_step", TaskStep(step_id="step-1", capability="fs.read").to_dict()),
        ]
        for name, payload in cases:
            with self.subTest(schema=name):
                self.assertEqual(validate_named(name, payload), [])

    def test_missing_required_field_is_reported(self):
        payload = _valid_identity()
        del payload["display_name"]
        errors = validate_named("agent_identity", payload)
        self.assertEqual(len(errors), 1)
        self.assertIn("display_name", errors[0])
        self.assertIn("required", errors[0])

    def test_task_record_requires_steps(self):
        payload = {"agent_id": "agent.x", "task_id": "task-1", "goal": "g", "status": "created"}
        errors = validate_named("task_record", payload)
        self.assertEqual(len(errors), 1)
        self.assertIn("$.steps: required", errors)

    def test_enum_out_of_range_is_reported(self):
        payload = PersonaState(agent_id="agent.x").to_dict()
        payload["style"] = "sarcastic"
        errors = validate_named("persona_state", payload)
        self.assertEqual(len(errors), 1)
        self.assertIn("not in", errors[0])
        self.assertIn("sarcastic", errors[0])

    def test_optional_field_may_be_none(self):
        # valid_to_ns is optional; None means "still valid", not a type error.
        payload = {
            "agent_id": "agent.x",
            "memory_id": "mem-1",
            "type": "semantic",
            "subject": "s",
            "predicate": "is",
            "object": "o",
            "content": "c",
            "confidence": 0.9,
            "valid_to_ns": None,
            "supersedes": None,
        }
        self.assertEqual(validate_named("memory_record", payload), [])

        device = DeviceRecord(device_id="dev-1", agent_id="agent.x").to_dict()
        device["last_heartbeat_ns"] = None
        self.assertEqual(validate_named("device_record", device), [])

    def test_additional_properties_rejects_unknown_field(self):
        payload = _valid_identity()
        payload["debug_override"] = True
        errors = validate_named("agent_identity", payload)
        self.assertEqual(len(errors), 1)
        self.assertIn("unexpected property", errors[0])
        self.assertIn("debug_override", errors[0])

    def test_nested_array_items_are_validated(self):
        payload = TaskRecord(
            agent_id="agent.x",
            goal="g",
            steps=[TaskStep(step_id="s1", capability="fs.read")],
        ).to_dict()
        payload["steps"][0]["status"] = "exploded"
        errors = validate_named("task_record", payload)
        self.assertEqual(len(errors), 1)
        self.assertIn("$.steps[0].status", errors[0])

    def test_numeric_bounds_are_enforced(self):
        payload = IntentState(agent_id="agent.x", goal="g").to_dict()
        payload["priority"] = 101
        self.assertIn("above maximum 100", validate_named("intent_state", payload)[0])

        payload["priority"] = -1
        self.assertIn("below minimum 0", validate_named("intent_state", payload)[0])

    def test_boolean_is_not_an_integer(self):
        payload = _valid_identity()
        payload["version"] = True
        errors = validate_named("agent_identity", payload)
        self.assertTrue(any("got boolean" in e for e in errors))

    def test_empty_string_violates_min_length(self):
        payload = _valid_identity()
        payload["display_name"] = ""
        errors = validate_named("agent_identity", payload)
        self.assertEqual(len(errors), 1)
        self.assertIn("minLength 1", errors[0])


class SchemaRegistryTests(unittest.TestCase):
    def test_validate_named_rejects_unknown_schema(self):
        with self.assertRaises(KeyError):
            validate_named("no_such_schema", {})

    def test_schema_registry_is_closed_and_versioned(self):
        self.assertEqual(schema_version(), SCHEMA_VERSION)
        self.assertEqual(
            sorted(SCHEMAS),
            sorted([
                "agent_identity", "persona_state", "intent_state", "device_record",
                "memory_record", "task_step", "task_record", "run_attempt",
                "event_envelope", "request_envelope", "response_envelope",
            ]),
        )
        for name, schema in SCHEMAS.items():
            with self.subTest(schema=name):
                self.assertFalse(schema["additionalProperties"])
                self.assertEqual(schema["type"], "object")
                self.assertIsInstance(schema["required"], list)

    def test_validate_returns_errors_with_path_prefix(self):
        errors = validate({"agent_id": "a"}, SCHEMAS["run_attempt"])
        self.assertTrue(errors)
        self.assertTrue(all(e.startswith("$.") for e in errors))


class LifecycleTableTests(unittest.TestCase):
    def test_lifecycle_table_matches_transition_map(self):
        table = lifecycle_table()
        self.assertEqual(sorted(table), sorted(LIFECYCLE_TRANSITIONS))
        for state, targets in table.items():
            with self.subTest(state=state):
                self.assertEqual(targets, sorted(LIFECYCLE_TRANSITIONS[state]))
                self.assertEqual(targets, sorted(targets))

    def test_finalized_is_terminal(self):
        table = lifecycle_table()
        self.assertEqual(table["finalized"], [])
        self.assertEqual(table["unconfigured"], ["finalized", "inactive"])
        self.assertIn("recovering", table["degraded"])
        self.assertIn("active", table["recovering"])

    def test_every_live_state_can_finalize(self):
        table = lifecycle_table()
        for state, targets in table.items():
            with self.subTest(state=state):
                if state == "finalized":
                    self.assertEqual(targets, [])
                else:
                    self.assertIn("finalized", targets)


if __name__ == "__main__":
    unittest.main()
