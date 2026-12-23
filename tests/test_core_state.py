"""CoreState persistence tests over an in-memory data disk double."""
import unittest

from pyvdisk.core.records import (
    AgentIdentity,
    DeviceRecord,
    IntentState,
    PersonaState,
    RunAttempt,
    SchemaError,
    TaskRecord,
    TaskStep,
)
from pyvdisk.core.state import (
    DEVICES_KEY,
    IDENTITY_KEY,
    INTENT_KEY,
    PERSONA_KEY,
    RUNS_KEY,
    TASKS_KEY,
    CoreState,
    CoreStateError,
)


class FakeCheckpoints:
    """In-memory stand-in for ``infrastructure.checkpoint.CheckpointStore``."""

    def __init__(self):
        self.data = {}
        self.writes = 0

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.writes += 1


class FakeDisk:
    """Mimics DataDisk: ``checkpoints`` exists only while mounted."""

    def __init__(self):
        self._store = FakeCheckpoints()
        self._mounted = False
        self.mount_calls = 0
        self.close_calls = 0

    def mount(self):
        self.mount_calls += 1
        self._mounted = True
        self.checkpoints = self._store
        return self

    def close(self):
        self.close_calls += 1
        self._mounted = False
        self.__dict__.pop("checkpoints", None)

    @property
    def mounted(self):
        return self._mounted


def _task(agent_id="agent.x", status="created", version=1, steps=None):
    return TaskRecord(
        agent_id=agent_id,
        task_id="task-1",
        goal="ship the core",
        status=status,
        version=version,
        steps=steps if steps is not None else [],
    )


class CoreStateLifecycleTests(unittest.TestCase):
    def test_unmounted_disk_is_mounted_lazily(self):
        disk = FakeDisk()
        state = CoreState(disk)
        self.assertFalse(state.mounted)
        self.assertIsNone(state.load_identity())
        self.assertTrue(disk.mounted)
        self.assertTrue(state.mounted)
        self.assertEqual(disk.mount_calls, 1)

    def test_mounted_disk_is_reused_without_second_mount(self):
        disk = FakeDisk().mount()
        state = CoreState(disk)
        self.assertTrue(state.mounted)
        state.load_identity()
        self.assertEqual(disk.mount_calls, 1)

    def test_close_releases_owned_mount_and_is_idempotent(self):
        disk = FakeDisk()
        state = CoreState(disk).mount()
        self.assertEqual(disk.close_calls, 0)
        state.close()
        self.assertEqual(disk.close_calls, 1)
        self.assertFalse(state.mounted)
        state.close()
        self.assertEqual(disk.close_calls, 1)

    def test_close_leaves_a_foreign_mount_alone(self):
        disk = FakeDisk().mount()
        state = CoreState(disk)
        state.close()
        self.assertEqual(disk.close_calls, 0)
        self.assertTrue(disk.mounted)

    def test_context_manager_mounts_and_closes(self):
        disk = FakeDisk()
        with CoreState(disk) as state:
            state.init_identity("Ada")
            self.assertTrue(disk.mounted)
        self.assertFalse(disk.mounted)
        self.assertEqual(disk.close_calls, 1)

    def test_remount_restores_state_from_disk(self):
        disk = FakeDisk()
        state = CoreState(disk).mount()
        identity = state.init_identity("Ada", agent_id="agent.ada")
        state.save_persona(PersonaState(agent_id="agent.ada", style="warm"))
        state.save_device(DeviceRecord(device_id="dev-1", agent_id="agent.ada"))
        state.save_task(_task(agent_id="agent.ada"))
        state.close()

        reopened = CoreState(disk).mount()
        self.assertEqual(reopened.load_identity().agent_id, "agent.ada")
        self.assertEqual(reopened.load_identity().display_name, "Ada")
        self.assertEqual(reopened.load_persona().style, "warm")
        self.assertEqual([d.device_id for d in reopened.list_devices()], ["dev-1"])
        self.assertEqual([t.task_id for t in reopened.list_tasks()], ["task-1"])
        self.assertEqual(reopened.load_identity().version, identity.version)

    def test_storage_keys_are_fixed(self):
        disk = FakeDisk()
        with CoreState(disk) as state:
            state.init_identity("Ada", agent_id="agent.ada")
            state.save_persona(PersonaState(agent_id="agent.ada"))
            state.save_intent(IntentState(agent_id="agent.ada", goal="g"))
            state.save_device(DeviceRecord(device_id="dev-1", agent_id="agent.ada"))
            state.save_task(_task(agent_id="agent.ada"))
            state.save_run(RunAttempt(task_id="task-1", step_id="s1"))
        self.assertEqual(
            sorted(disk._store.data),
            sorted([IDENTITY_KEY, PERSONA_KEY, INTENT_KEY, DEVICES_KEY, TASKS_KEY, RUNS_KEY]),
        )


class CoreStateIdentityTests(unittest.TestCase):
    def setUp(self):
        self.state = CoreState(FakeDisk()).mount()

    def test_init_identity_persists_version_one(self):
        identity = self.state.init_identity("Ada", agent_id="agent.ada")
        self.assertEqual(identity.version, 1)
        self.assertEqual(identity.agent_id, "agent.ada")
        loaded = self.state.load_identity()
        self.assertEqual(loaded.display_name, "Ada")
        self.assertGreater(loaded.updated_at_ns, 0)

    def test_save_identity_increments_version(self):
        identity = self.state.init_identity("Ada", agent_id="agent.ada")
        renamed = identity.copy()
        renamed.display_name = "Ada Lovelace"
        saved = self.state.save_identity(renamed)
        self.assertEqual(saved.version, identity.version + 1)
        self.assertEqual(self.state.load_identity().display_name, "Ada Lovelace")

    def test_same_version_save_is_accepted_and_advances(self):
        # same-version is not stale; identity writes always advance the version counter
        identity = self.state.init_identity("Ada", agent_id="agent.ada")
        first = self.state.save_identity(identity)
        second = self.state.save_identity(first)
        self.assertEqual(second.version, first.version + 1)
        self.assertEqual(self.state.load_identity().version, second.version)

    def test_identity_rejects_empty_display_name(self):
        with self.assertRaises(SchemaError):
            self.state.init_identity("   ")

    def test_stale_identity_is_rejected(self):
        identity = self.state.init_identity("Ada", agent_id="agent.ada")
        self.state.save_identity(identity)  # version 2
        stale = identity.copy()
        stale.version = 1
        with self.assertRaises(CoreStateError) as ctx:
            self.state.save_identity(stale)
        self.assertEqual(str(ctx.exception), "stale version")
        self.assertEqual(self.state.load_identity().version, 2)

    def test_save_identity_rejects_foreign_type(self):
        with self.assertRaises(CoreStateError):
            self.state.save_identity("not-an-identity")


class CoreStatePersonaIntentTests(unittest.TestCase):
    def setUp(self):
        self.state = CoreState(FakeDisk()).mount()
        self.identity = self.state.init_identity("Ada", agent_id="agent.ada")

    def test_persona_roundtrip(self):
        persona = PersonaState(agent_id="agent.ada", style="warm", values=["precision"])
        saved = self.state.save_persona(persona)
        self.assertEqual(saved.version, 1)
        loaded = self.state.load_persona()
        self.assertEqual(loaded.style, "warm")
        self.assertEqual(loaded.values, ["precision"])

    def test_update_persona_bumps_version_and_source_event(self):
        self.state.save_persona(PersonaState(agent_id="agent.ada"))
        updated = self.state.update_persona("operator.feedback", style="formal", detail_level="low")
        self.assertEqual(updated.version, 2)
        self.assertEqual(updated.source_event, "operator.feedback")
        self.assertEqual(self.state.load_persona().style, "formal")

    def test_update_persona_bootstraps_from_identity(self):
        self.assertIsNone(self.state.load_persona())
        created = self.state.update_persona("agent.bootstrap", style="neutral")
        self.assertEqual(created.agent_id, "agent.ada")
        self.assertEqual(self.state.load_persona().style, "neutral")

    def test_update_persona_rejects_unknown_field(self):
        self.state.save_persona(PersonaState(agent_id="agent.ada"))
        with self.assertRaises(SchemaError):
            self.state.update_persona("bad", mood="grumpy")

    def test_stale_persona_is_rejected(self):
        persona = PersonaState(agent_id="agent.ada", version=3)
        self.state.save_persona(persona)
        stale = PersonaState(agent_id="agent.ada", version=2)
        with self.assertRaises(CoreStateError):
            self.state.save_persona(stale)

    def test_intent_roundtrip_and_stale_guard(self):
        self.assertIsNone(self.state.load_intent())
        intent = IntentState(agent_id="agent.ada", goal="ship", priority=80)
        self.state.save_intent(intent)
        self.assertEqual(self.state.load_intent().goal, "ship")

        newer = IntentState(agent_id="agent.ada", intent_id=intent.intent_id, goal="ship v2", version=2)
        self.state.save_intent(newer)
        with self.assertRaises(CoreStateError):
            self.state.save_intent(intent)


class CoreStateDeviceTests(unittest.TestCase):
    def setUp(self):
        self.state = CoreState(FakeDisk()).mount()

    def test_device_crud(self):
        record = DeviceRecord(device_id="dev-1", agent_id="agent.x", lifecycle="inactive")
        saved = self.state.save_device(record)
        self.assertEqual(saved.version, 1)
        self.assertEqual(self.state.get_device("dev-1").lifecycle, "inactive")

        promoted = self.state.save_device(record.transition("active"))
        self.assertEqual(promoted.lifecycle, "active")
        self.assertEqual(promoted.version, 2)

    def test_list_devices_is_sorted(self):
        for device_id in ("dev-2", "dev-1", "dev-3"):
            self.state.save_device(DeviceRecord(device_id=device_id, agent_id="agent.x"))
        self.assertEqual([d.device_id for d in self.state.list_devices()], ["dev-1", "dev-2", "dev-3"])

    def test_remove_device(self):
        self.state.save_device(DeviceRecord(device_id="dev-1", agent_id="agent.x"))
        self.assertTrue(self.state.remove_device("dev-1"))
        self.assertIsNone(self.state.get_device("dev-1"))
        self.assertFalse(self.state.remove_device("dev-1"))
        self.assertEqual(self.state.list_devices(), [])

    def test_invalid_device_is_rejected_before_write(self):
        with self.assertRaises(SchemaError):
            self.state.save_device(DeviceRecord(device_id="dev-1", agent_id="agent.x", lifecycle="zombie"))
        self.assertIsNone(self.state.get_device("dev-1"))


class CoreStateTaskRunTests(unittest.TestCase):
    def setUp(self):
        self.state = CoreState(FakeDisk()).mount()

    def test_task_roundtrip_with_steps(self):
        task = _task(steps=[
            TaskStep(step_id="s1", capability="fs.read"),
            TaskStep(step_id="s2", capability="fs.write", depends_on=["s1"]),
        ])
        saved = self.state.save_task(task)
        self.assertEqual(saved.version, 1)
        loaded = self.state.get_task("task-1")
        self.assertEqual([s.step_id for s in loaded.steps], ["s1", "s2"])
        self.assertEqual(loaded.steps[1].depends_on, ["s1"])
        self.assertEqual(len(self.state.list_tasks()), 1)

    def test_task_step_dependency_must_exist(self):
        broken = _task(steps=[TaskStep(step_id="s1", capability="fs.read", depends_on=["ghost"])])
        with self.assertRaises(SchemaError) as ctx:
            self.state.save_task(broken)
        self.assertIn("unknown step ghost", str(ctx.exception))
        self.assertIsNone(self.state.get_task("task-1"))
        self.assertEqual(self.state.list_tasks(), [])

    def test_task_duplicate_step_ids_are_rejected(self):
        duplicated = _task(steps=[
            TaskStep(step_id="s1", capability="a"),
            TaskStep(step_id="s1", capability="b"),
        ])
        with self.assertRaises(SchemaError):
            self.state.save_task(duplicated)

    def test_task_status_filter(self):
        self.state.save_task(_task(steps=[]))
        other = TaskRecord(agent_id="agent.x", task_id="task-2", goal="g", status="running")
        self.state.save_task(other)
        self.assertEqual([t.task_id for t in self.state.list_tasks("running")], ["task-2"])
        self.assertEqual(len(self.state.list_tasks("created")), 1)
        self.assertEqual(self.state.list_tasks("failed"), [])

    def test_stale_task_version_is_rejected(self):
        self.state.save_task(_task(version=5))
        with self.assertRaises(CoreStateError) as ctx:
            self.state.save_task(_task(version=4, status="planned"))
        self.assertEqual(str(ctx.exception), "stale version")
        self.assertEqual(self.state.get_task("task-1").version, 5)

    def test_run_roundtrip_and_filter(self):
        run = RunAttempt(task_id="task-1", step_id="s1", device_id="dev-1")
        saved = self.state.save_run(run)
        self.assertEqual(saved.run_id, run.run_id)
        self.assertEqual(self.state.get_run(run.run_id).task_id, "task-1")
        self.assertEqual(len(self.state.list_runs("task-1")), 1)
        self.assertEqual(self.state.list_runs("task-other"), [])

        finished = run.copy()
        finished.status = "succeeded"
        self.state.save_run(finished)
        self.assertEqual(self.state.get_run(run.run_id).status, "succeeded")

    def test_missing_records_return_none(self):
        self.assertIsNone(self.state.get_task("nope"))
        self.assertIsNone(self.state.get_run("nope"))
        self.assertIsNone(self.state.get_device("nope"))
        self.assertIsNone(self.state.load_identity())
        self.assertIsNone(self.state.load_persona())
        self.assertIsNone(self.state.load_intent())


class CoreStateSchemaGuardTests(unittest.TestCase):
    def setUp(self):
        self.disk = FakeDisk()
        self.state = CoreState(self.disk).mount()

    def test_unknown_field_in_stored_identity_raises_schema_error(self):
        payload = AgentIdentity.create("Ada", agent_id="agent.ada").to_dict()
        payload["shadow_profile"] = {"admin": True}
        self.disk.checkpoints.set(IDENTITY_KEY, payload)
        with self.assertRaises(SchemaError) as ctx:
            self.state.load_identity()
        self.assertIn("shadow_profile", str(ctx.exception))

    def test_unknown_field_in_stored_task_raises_schema_error(self):
        payload = _task().to_dict()
        payload["injected"] = 1
        self.disk.checkpoints.set(TASKS_KEY, {"schema_version": 1, "items": {"task-1": payload}})
        with self.assertRaises(SchemaError):
            self.state.get_task("task-1")

    def test_unknown_step_field_raises_schema_error(self):
        payload = _task(steps=[TaskStep(step_id="s1", capability="a").to_dict()]).to_dict()
        payload["steps"][0]["silent_flag"] = True
        self.disk.checkpoints.set(TASKS_KEY, {"schema_version": 1, "items": {"task-1": payload}})
        with self.assertRaises(SchemaError):
            self.state.get_task("task-1")

    def test_corrupt_collection_envelope_raises_core_state_error(self):
        self.disk.checkpoints.set(TASKS_KEY, ["not", "a", "mapping"])
        with self.assertRaises(CoreStateError):
            self.state.list_tasks()

    def test_corrupt_items_envelope_raises_core_state_error(self):
        self.disk.checkpoints.set(TASKS_KEY, {"schema_version": 1, "items": 7})
        with self.assertRaises(CoreStateError):
            self.state.list_tasks()


class CoreStateNamespaceTests(unittest.TestCase):
    def setUp(self):
        self.disk = FakeDisk()
        self.state = CoreState(self.disk).mount()

    def test_protected_roots_are_refused(self):
        for root in CoreState.PROTECTED_ROOTS:
            with self.subTest(root=root):
                with self.assertRaises(CoreStateError) as ctx:
                    self.state.raw_get(root)
                self.assertIn("protected namespace", str(ctx.exception))
                with self.assertRaises(CoreStateError):
                    self.state.raw_get(root + "/persona.json")

    def test_protected_roots_is_the_locked_tuple(self):
        self.assertEqual(
            CoreState.PROTECTED_ROOTS,
            ("/.core", "/.memory", "/.tasks", "/.events", "/.system"),
        )

    def test_raw_get_reads_migration_namespace(self):
        self.disk.checkpoints.set("/legacy/migrated", {"note": "old data"})
        self.assertEqual(self.state.raw_get("/legacy/migrated"), {"note": "old data"})
        self.assertIsNone(self.state.raw_get("/legacy/absent"))

    def test_raw_get_rejects_empty_key(self):
        with self.assertRaises(CoreStateError):
            self.state.raw_get("")

    def test_snapshot_is_json_shaped(self):
        state = self.state
        state.init_identity("Ada", agent_id="agent.ada")
        state.save_persona(PersonaState(agent_id="agent.ada"))
        state.save_intent(IntentState(agent_id="agent.ada", goal="g"))
        state.save_device(DeviceRecord(device_id="dev-1", agent_id="agent.ada"))
        state.save_task(_task(agent_id="agent.ada"))
        state.save_run(RunAttempt(task_id="task-1", step_id="s1"))

        snap = state.snapshot()
        self.assertEqual(
            sorted(snap),
            sorted(["mounted", "identity", "persona", "intent", "devices", "tasks", "runs", "versions"]),
        )
        self.assertTrue(snap["mounted"])
        self.assertEqual(snap["identity"]["agent_id"], "agent.ada")
        self.assertEqual(len(snap["devices"]), 1)
        self.assertEqual(len(snap["tasks"]), 1)
        self.assertEqual(len(snap["runs"]), 1)
        self.assertIn("__core_identity__", snap["versions"])

    def test_snapshot_of_empty_state(self):
        snap = self.state.snapshot()
        self.assertIsNone(snap["identity"])
        self.assertEqual(snap["devices"], [])
        self.assertEqual(snap["tasks"], [])


if __name__ == "__main__":
    unittest.main()
