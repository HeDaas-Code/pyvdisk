"""Recovery & persistence tests for the embeddable Agent Core.

Every test drives one *real* ``.vdisk`` image through the public facades, closes
the core, reopens the same image from scratch and asserts on concrete values the
reopened core reports.  Nothing here uses "does not raise" as an oracle: each
assertion names the field and the expected value, derived from the implementation
(``CoreState`` / ``TaskRuntime`` / ``MemoryStore`` / ``EventBus`` / ``DeviceRegistry``).

Scope rule: these cases must stay disjoint from ``tests/test_agent_embedding.py``,
which covers the single-process happy path (identity bootstrap, one task run,
memory round-trip, event verify).  Here the subject is the *boundary*: process
exit, restart, and interrupted work.

Implementation quirks that shape the assertions below are listed at each spot
and reported back to the requester; ``pyvdisk/**`` is deliberately untouched.
"""
import os
import tempfile
import unittest

from pyvdisk.agent import AgentCore, AgentCoreConfig

IMAGE_SIZE_BYTES = 8 * 1024 * 1024
EVENT_TOPIC = "/agent/recovery"
DEVICE_ID = "device.desktop.main"


class RecoveryTestBase(unittest.TestCase):
    """One temporary directory per test, holding one real image."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "recovery.vdisk")

    def tearDown(self):
        self.tmp.cleanup()

    def open_core(self):
        return AgentCore.open(
            self.path,
            config=AgentCoreConfig(display_name="Echo", size_bytes=IMAGE_SIZE_BYTES),
        )

    def register_device(self, core, capabilities=("file.read", "file.write")):
        return core.devices.register(
            DEVICE_ID, device_type="desktop", capabilities=list(capabilities),
            activate=True)


class IdentityPersistenceTests(RecoveryTestBase):
    def test_identity_and_persona_survive_reopen(self):
        with self.open_core() as core:
            agent_id = core.identity.agent_id
            continuity_id = core.identity.continuity_id
            identity_version = core.identity.version
            self.assertEqual(core.persona.detail_level, "high")
            self.assertEqual(core.persona.version, 1)

            updated = core.state.update_persona("evt-x", detail_level="low")
            self.assertEqual(updated.detail_level, "low")
            self.assertEqual(updated.source_event, "evt-x")
            self.assertEqual(updated.version, 2)

        with self.open_core() as core:
            self.assertEqual(core.identity.agent_id, agent_id)
            self.assertEqual(core.identity.continuity_id, continuity_id)
            self.assertEqual(core.identity.version, identity_version)
            self.assertEqual(core.identity.display_name, "Echo")

            persona = core.persona
            self.assertEqual(persona.agent_id, agent_id)
            self.assertEqual(persona.detail_level, "low")
            self.assertEqual(persona.version, 2)
            self.assertEqual(persona.source_event, "evt-x")
            # Untouched fields keep their bootstrap values.
            self.assertEqual(persona.style, "direct")
            self.assertEqual(persona.language, "zh-CN")


class DevicePersistenceTests(RecoveryTestBase):
    def test_device_lifecycle_and_version_monotonic_across_reopen(self):
        observed = []

        with self.open_core() as core:
            registered = self.register_device(core, ["file.read"])
            self.assertEqual(registered.lifecycle, "active")
            self.assertEqual(registered.version, 2)  # register=1, activate=2
            observed.append(registered.version)

            degraded = core.devices.degrade(DEVICE_ID)
            self.assertEqual(degraded.lifecycle, "degraded")
            self.assertEqual(degraded.version, 3)
            self.assertEqual(degraded.capabilities, ["file.read"])
            observed.append(degraded.version)

        with self.open_core() as core:
            record = core.devices.get(DEVICE_ID)
            observed.append(record.version)
            self.assertEqual(record.lifecycle, "degraded")
            self.assertEqual(record.version, 3)
            self.assertEqual(record.agent_id, core.identity.agent_id)
            self.assertEqual(record.capabilities, ["file.read"])
            # A degraded device is not offered as a capability provider.
            self.assertEqual(core.devices.find_capability("file.read"), [])

            recovered = core.devices.recover(DEVICE_ID)
            self.assertEqual(recovered.lifecycle, "active")
            # degraded -> recovering -> active: two edges, two version bumps.
            self.assertEqual(recovered.version, 5)
            self.assertGreater(recovered.version, record.version)
            observed.append(recovered.version)

        with self.open_core() as core:
            record = core.devices.get(DEVICE_ID)
            observed.append(record.version)
            self.assertEqual(record.lifecycle, "active")
            self.assertEqual(record.version, 5)
            self.assertEqual([d.device_id for d in core.devices.find_capability("file.read")],
                             [DEVICE_ID])

        # Registration version observed across all three sessions never rewinds.
        self.assertEqual(observed, [2, 3, 3, 5, 5])
        self.assertEqual(observed, sorted(observed))


class TaskPersistenceTests(RecoveryTestBase):
    def _two_step_task(self, core):
        return core.tasks.create(
            "read then write",
            [
                {"step_id": "step.one", "capability": "file.read",
                 "target_device": DEVICE_ID},
                {"step_id": "step.two", "capability": "file.write",
                 "target_device": DEVICE_ID, "depends_on": ["step.one"]},
            ],
        )

    def test_task_graph_and_run_record_survive_reopen(self):
        with self.open_core() as core:
            self.register_device(core)
            task = self._two_step_task(core)
            task_id = task.task_id
            self.assertEqual(task.status, "created")
            self.assertEqual([s.step_id for s in core.tasks.ready_steps(task_id)],
                             ["step.one"])

            core.tasks.plan(task_id)
            core.tasks.start(task_id)
            run = core.tasks.begin_step(task_id, "step.one", idempotency_key="one-1")
            run_id = run.run_id
            self.assertEqual(run.status, "running")
            self.assertEqual(run.attempt, 1)
            self.assertEqual(run.step_id, "step.one")

            done = core.tasks.complete_step(task_id, "step.one", output_ref="/out/one.md")
            # step.two is still pending, so the task is not auto-completed.
            self.assertEqual(done.status, "running")

        with self.open_core() as core:
            task = core.tasks.get(task_id)
            self.assertEqual(task.task_id, task_id)
            self.assertEqual(task.status, "running")
            self.assertEqual(task.goal, "read then write")

            first = task.step("step.one")
            self.assertEqual(first.status, "succeeded")
            self.assertEqual(first.output_ref, "/out/one.md")
            self.assertEqual(first.run_id, run_id)
            self.assertEqual(first.attempts, 1)

            second = task.step("step.two")
            self.assertEqual(second.status, "pending")
            self.assertIsNone(second.run_id)
            self.assertEqual(second.depends_on, ["step.one"])
            self.assertEqual(second.attempts, 0)

            # The dependency was satisfied before the restart, so it is ready now.
            self.assertEqual([s.step_id for s in core.tasks.ready_steps(task_id)],
                             ["step.two"])

            runs = core.state.list_runs(task_id)
            self.assertEqual([r.run_id for r in runs], [run_id])
            self.assertEqual(runs[0].status, "succeeded")
            self.assertEqual(runs[0].result_ref, "/out/one.md")
            self.assertEqual(runs[0].idempotency_key, "one-1")

            snapshot = core.tasks.snapshot(task_id)
            self.assertEqual(snapshot["status"], "running")
            self.assertEqual(snapshot["steps_total"], 2)
            self.assertEqual(snapshot["step_counts"]["succeeded"], 1)
            self.assertEqual(snapshot["step_counts"]["pending"], 1)
            self.assertEqual(snapshot["ready_steps"], ["step.two"])


class InterruptedRunTests(RecoveryTestBase):
    def test_interrupted_step_returns_to_retryable_state(self):
        with self.open_core() as core:
            self.register_device(core)
            task = core.tasks.create(
                "interrupt me",
                [
                    {"step_id": "step.one", "capability": "file.read",
                     "target_device": DEVICE_ID},
                    {"step_id": "step.two", "capability": "file.write",
                     "target_device": DEVICE_ID, "depends_on": ["step.one"]},
                ],
            )
            task_id = task.task_id
            core.tasks.plan(task_id)
            core.tasks.start(task_id)
            run = core.tasks.begin_step(task_id, "step.one")
            run_id = run.run_id
            # Close without complete_step: the step and its run stay "running".
            self.assertEqual(run.status, "running")

        with self.open_core() as core:
            task = core.tasks.get(task_id)
            self.assertEqual(task.status, "running")
            stuck = task.step("step.one")
            self.assertEqual(stuck.status, "running")
            self.assertEqual(stuck.attempts, 1)
            self.assertEqual(stuck.run_id, run_id)
            self.assertEqual(core.state.get_run(run_id).status, "running")
            # A half-finished step must not be reported as ready.
            self.assertTrue(all(s.step_id != "step.one"
                                for s in core.tasks.ready_steps(task_id)))

            recovered = core.tasks.recover(task_id)
            self.assertEqual(recovered.status, "running")

            first = recovered.step("step.one")
            self.assertEqual(first.status, "pending")
            self.assertIsNone(first.run_id)
            # The whole point of the attempt counter: it must not reset to 0.
            self.assertEqual(first.attempts, 1)

            interrupted = core.state.get_run(run_id)
            self.assertEqual(interrupted.status, "failed")
            self.assertEqual(interrupted.error_ref, "interrupted")
            self.assertIsNotNone(interrupted.finished_at_ns)
            self.assertEqual(interrupted.attempt, 1)

            self.assertEqual(recovered.step("step.two").status, "pending")
            self.assertEqual([s.step_id for s in core.tasks.ready_steps(task_id)],
                             ["step.one"])

            # Retryable in practice: a new attempt is issued and numbered 2.
            retry = core.tasks.begin_step(task_id, "step.one")
            self.assertEqual(retry.attempt, 2)
            self.assertNotEqual(retry.run_id, run_id)
            self.assertEqual(core.tasks.get(task_id).step("step.one").attempts, 2)


class EventContinuityTests(RecoveryTestBase):
    def test_event_sequence_continues_after_reopen(self):
        with self.open_core() as core:
            seqs = [core.events.append(EVENT_TOPIC, "core.marked", {"n": n}).sequence
                    for n in (1, 2, 3)]
            self.assertEqual(seqs, [1, 2, 3])
            self.assertEqual(core.events.last_seq(EVENT_TOPIC), 3)

        with self.open_core() as core:
            self.assertEqual(core.events.count(EVENT_TOPIC), 3)
            self.assertEqual(core.events.last_seq(EVENT_TOPIC), 3)
            self.assertTrue(core.events.verify(EVENT_TOPIC))

            fourth = core.events.append(EVENT_TOPIC, "core.marked", {"n": 4})
            self.assertEqual(fourth.sequence, 4)
            self.assertEqual(core.events.last_seq(EVENT_TOPIC), 4)
            self.assertEqual(core.events.count(EVENT_TOPIC), 4)
            self.assertTrue(core.events.verify(EVENT_TOPIC))
            self.assertTrue(core.events.verify())
            self.assertEqual([e.sequence for e in core.events.read(EVENT_TOPIC, after_seq=2)],
                             [3, 4])
            self.assertEqual([e.payload["n"] for e in core.events.read(EVENT_TOPIC)],
                             [1, 2, 3, 4])


class MemoryPersistenceTests(RecoveryTestBase):
    def test_memory_provenance_and_multivalued_predicate_survive_reopen(self):
        with self.open_core() as core:
            self.register_device(core)
            first = core.memory.remember(
                "user", "is", "in_shanghai", "用户在上海",
                source_event="evt-42", source_device=DEVICE_ID)
            self.assertEqual(first.source_event, "evt-42")
            self.assertEqual(first.source_device, DEVICE_ID)
            first_id = first.memory_id

        with self.open_core() as core:
            hits = core.memory.recall("上海", limit=5)
            self.assertEqual([m.memory_id for m in hits], [first_id])
            restored = hits[0]
            self.assertEqual(restored.subject, "user")
            self.assertEqual(restored.predicate, "is")
            self.assertEqual(restored.object, "in_shanghai")
            self.assertEqual(restored.source_event, "evt-42")
            self.assertEqual(restored.source_device, DEVICE_ID)
            self.assertEqual(restored.content, "用户在上海")
            self.assertEqual(restored.version, 1)

            # "prefers" is multi-valued (memory/conflict.py:27-29): two different
            # objects are two independent facts, not a conflict.
            a = core.memory.remember("user", "prefers", "compact_tables", "用户偏好紧凑表格")
            b = core.memory.remember("user", "prefers", "wide_margins", "用户偏好宽边距")
            self.assertNotEqual(a.memory_id, b.memory_id)

            active = core.memory.list()
            self.assertEqual(len(active), 3)
            prefers = [m for m in active if m.predicate == "prefers"]
            self.assertEqual(sorted(m.object for m in prefers),
                             ["compact_tables", "wide_margins"])
            self.assertTrue(all(m.superseded_by is None for m in prefers))
            self.assertTrue(all(m.valid_to_ns is None for m in prefers))
            self.assertEqual(core.memory.get(a.memory_id).object, "compact_tables")
            self.assertEqual(core.memory.get(b.memory_id).object, "wide_margins")

        with self.open_core() as core:
            active = core.memory.list()
            self.assertEqual(len(active), 3)
            by_object = {m.object: m for m in active}
            self.assertEqual(sorted(by_object), ["compact_tables", "in_shanghai",
                                                 "wide_margins"])
            self.assertEqual(by_object["in_shanghai"].source_event, "evt-42")
            self.assertEqual(by_object["in_shanghai"].source_device, DEVICE_ID)
            self.assertEqual(len([m for m in active if m.predicate == "prefers"]), 2)


class SnapshotConsistencyTests(RecoveryTestBase):
    def test_snapshot_matches_before_and_after_reopen(self):
        with self.open_core() as core:
            self.register_device(core, ["file.read"])
            core.devices.register("device.laptop.aux", device_type="laptop",
                                  capabilities=["file.write"])
            task = core.tasks.create(
                "one step",
                [{"step_id": "s1", "capability": "file.read", "target_device": DEVICE_ID}])
            core.tasks.plan(task.task_id)
            core.tasks.start(task.task_id)
            core.events.append(EVENT_TOPIC, "core.marked", {"n": 1})
            task_id = task.task_id
            before = core.snapshot()

        with self.open_core() as core:
            after = core.snapshot()

            # Identity is byte-identical after a restart: no field regenerated.
            self.assertEqual(after["identity"], before["identity"])
            self.assertEqual(after["identity"]["agent_id"], before["identity"]["agent_id"])
            self.assertEqual(after["persona"], before["persona"])
            self.assertEqual(after["persona"]["detail_level"], "high")

            self.assertEqual(len(after["devices"]), len(before["devices"]))
            self.assertEqual(len(after["devices"]), 2)
            self.assertEqual(sorted(d["device_id"] for d in after["devices"]),
                             ["device.desktop.main", "device.laptop.aux"])

            self.assertEqual(len(after["tasks"]), len(before["tasks"]))
            self.assertEqual(len(after["tasks"]), 1)
            self.assertEqual(after["tasks"][0]["task_id"], task_id)
            self.assertEqual(after["tasks"][0]["status"], "running")

            self.assertEqual(after["runs"], before["runs"])
            self.assertEqual(after["config"]["display_name"], "Echo")
            self.assertEqual(after["config"]["memory_policy"], "newest_wins")
            self.assertIn("event_topics", after)
            self.assertTrue(after["mounted"])


class CloseIdempotencyTests(RecoveryTestBase):
    def test_close_twice_and_reads_after_close(self):
        from pyvdisk.core.state import CoreStateError

        core = self.open_core()
        try:
            agent_id = core.identity.agent_id
            core.events.append(EVENT_TOPIC, "core.marked", {"n": 1})

            core.close()
            self.assertTrue(core.closed)
            self.assertFalse(core.state.mounted)

            core.close()  # second close: no exception, no extra checkpoint
            self.assertTrue(core.closed)
            self.assertFalse(core.state.mounted)

            # Sticky close: a closed CoreState refuses storage access instead
            # of silently re-mounting the image underneath the caller.
            with self.assertRaises(CoreStateError):
                _ = core.identity
            self.assertFalse(core.state.mounted)
            self.assertTrue(core.closed)

            # In-memory event readers go through the same facade guard.
            with self.assertRaises(Exception):
                core.events.last_seq(EVENT_TOPIC)
        finally:
            if getattr(core.disk, "mounted", False):
                core.disk.close()

    def test_state_writes_after_close_are_not_silently_dropped(self):
        """A post-close write must raise; it must never be accepted and vanish."""
        core = self.open_core()
        agent_id = core.identity.agent_id
        core.close()
        with self.assertRaises(Exception):
            core.state.update_persona("evt-after-close", detail_level="medium")
        if getattr(core.disk, "mounted", False):
            core.disk.close()

        with self.open_core() as reopened:
            self.assertEqual(reopened.identity.agent_id, agent_id)
            persona = reopened.persona
            self.assertEqual(persona.detail_level, "high")
            self.assertEqual(persona.version, 1)


if __name__ == "__main__":
    unittest.main()
