"""Embedding tests: a host application opens the core, uses it, closes it.

The image is a real ``.vdisk`` in a temporary directory, so these tests also
prove close/reopen persistence and that borrowing a caller-owned disk never
closes it.
"""
import os
import tempfile
import unittest

from pyvdisk.agent import AgentCore, AgentCoreConfig, AgentCoreError
from pyvdisk.core.records import TaskStep
from pyvdisk.device.local import CapabilitySpec, LocalDeviceAgent
from pyvdisk.protocol.envelopes import EventEnvelope


class _Response:
    def __init__(self, request_id, output, status="completed"):
        self.request_id = request_id
        self.status = status
        self.output = dict(output)
        self.artifacts = []
        self.error = None
        self.event_seq = 1

    @property
    def ok(self):
        return self.status == "completed"


class _Transport:
    """Records every request and answers per capability."""

    def __init__(self, outputs=None, failures=()):
        self.outputs = dict(outputs or {})
        self.failures = set(failures)
        self.requests = []

    def call(self, request):
        self.requests.append(request)
        capability = getattr(request, "capability", None)
        if capability in self.failures:
            return _Response(getattr(request, "request_id", ""), {}, status="failed")
        return _Response(getattr(request, "request_id", ""),
                         self.outputs.get(capability, {"ok": True}))


class EmbeddedCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "agent.vdisk")

    def tearDown(self):
        self.tmp.cleanup()

    def open_core(self, **kw):
        config = AgentCoreConfig(display_name="Echo", size_bytes=8 * 1024 * 1024, **kw)
        return AgentCore.open(self.path, config=config)

    def test_create_bootstraps_identity_and_persona(self):
        with self.open_core() as core:
            self.assertTrue(core.identity.agent_id)
            self.assertTrue(core.identity.continuity_id)
            self.assertEqual(core.identity.display_name, "Echo")
            persona = core.persona
            self.assertIsNotNone(persona)
            self.assertEqual(persona.agent_id, core.identity.agent_id)

    def test_create_refuses_to_overwrite(self):
        config = AgentCoreConfig(display_name="Echo", size_bytes=8 * 1024 * 1024)
        with AgentCore.create(self.path, config) as core:
            agent_id = core.identity.agent_id
        with self.assertRaises(AgentCoreError):
            AgentCore.create(self.path, config)
        with self.open_core(auto_create=False) as reopened:
            self.assertEqual(reopened.identity.agent_id, agent_id)

    def test_device_registration_and_activation(self):
        with self.open_core() as core:
            record = core.devices.register(
                "device.desktop.main", device_type="desktop",
                capabilities=["file.read"], activate=True)
            self.assertEqual(record.lifecycle, "active")
            self.assertEqual(record.agent_id, core.identity.agent_id)
            self.assertEqual([d.device_id for d in core.devices.list()],
                             ["device.desktop.main"])
            hits = core.devices.find_capability("file.read")
            self.assertEqual([h.device_id for h in hits], ["device.desktop.main"])

    def test_unknown_device_lookup_raises(self):
        with self.open_core() as core:
            with self.assertRaises(AgentCoreError):
                core.devices.get("device.nope")

    def test_task_lifecycle_with_real_storage(self):
        with self.open_core() as core:
            core.devices.register("device.desktop.main", capabilities=["file.read"],
                                  activate=True)
            task = core.tasks.create(
                "read the report",
                [TaskStep(step_id="read", capability="file.read",
                          target_device="device.desktop.main",
                          input={"path": "/reports/q4.md"})])
            self.assertEqual(task.status, "created")
            self.assertEqual([s.step_id for s in core.tasks.ready_steps(task.task_id)],
                             ["read"])
            core.tasks.plan(task.task_id)
            core.tasks.start(task.task_id)
            run = core.tasks.begin_step(task.task_id, "read", idempotency_key="k1")
            self.assertEqual(run.status, "running")
            done = core.tasks.complete_step(task.task_id, "read", output_ref="/out.md")
            self.assertEqual(done.status, "completed")
            self.assertEqual(core.tasks.get(task.task_id).status, "completed")

    def test_tasks_run_dispatches_through_transport(self):
        with self.open_core() as core:
            core.devices.register("device.desktop.main", capabilities=["file.read"],
                                  activate=True)
            task = core.tasks.create(
                "read",
                [{"step_id": "read", "capability": "file.read",
                  "target_device": "device.desktop.main"}])
            transport = _Transport({"file.read": {"chars": 42}})
            result = core.tasks.run(task.task_id, transport=transport)
            self.assertEqual(result.status, "completed")
            self.assertEqual(core.tasks.get(task.task_id).status, "completed")
            self.assertEqual(len(transport.requests), 1)
            self.assertEqual(transport.requests[0].capability, "file.read")

    def test_local_device_runs_task_and_reopens_with_output_and_events(self):
        calls = []

        def remember(args):
            calls.append(args)
            return {"output_ref": args["path"]}

        with self.open_core() as core:
            device = LocalDeviceAgent("desktop", core.identity.agent_id,
                                      [CapabilitySpec("note.ref", remember)])
            task = core.tasks.create("remember the note", [
                {"step_id": "note", "capability": "note.ref", "target_device": "desktop",
                 "input": {"path": "/notes/one.md"}},
            ])
            result = core.tasks.run(task.task_id, transport=device)
            self.assertEqual(result.status, "completed")
            self.assertEqual(calls, [{"path": "/notes/one.md"}])

        with self.open_core() as core:
            saved = core.tasks.get(task.task_id)
            self.assertEqual(saved.step("note").output_ref, "/notes/one.md")
            events = core.events.read("/agent/task/progress")
            self.assertEqual([e.type for e in events],
                             ["step.started", "step.completed", "task.completed"])
            self.assertTrue(all(isinstance(e, EventEnvelope) and e.task_id == task.task_id
                                for e in events))
            self.assertTrue(core.events.verify())

    def test_resume_shares_run_progress_topic_and_uses_updated_device(self):
        with self.open_core() as core:
            core.devices.register("desktop", activate=True)
            core.devices.set_capabilities("desktop", ["file.read"])
            self.assertEqual([d.device_id for d in core.devices.find_capability("file.read")], ["desktop"])
            task = core.tasks.create("resume", [{
                "step_id": "read", "capability": "file.read", "target_device": "desktop",
            }])
            core.tasks.plan(task.task_id)
            core.tasks.start(task.task_id)
            observer = core.events.subscribe("/agent/task/progress")
            result = core.tasks.resume(task.task_id, transport=_Transport({"file.read": {"chars": 2}}))
            self.assertEqual(result.status, "completed")
            self.assertEqual([e.type for e in observer.poll()],
                             ["step.started", "step.completed", "task.completed"])

    def test_tasks_run_without_transport_explains_itself(self):
        with self.open_core() as core:
            task = core.tasks.create("no-op", [{"step_id": "s1", "capability": "x"}])
            with self.assertRaises(AgentCoreError):
                core.tasks.run(task.task_id)

    def test_memory_roundtrip_and_recall(self):
        with self.open_core() as core:
            record = core.memory.remember("user", "prefers", "compact_tables",
                                          "用户偏好紧凑表格")
            self.assertTrue(record.memory_id)
            self.assertEqual([m.memory_id for m in core.memory.recall("紧凑")],
                             [record.memory_id])
            self.assertEqual(len(core.memory.list()), 1)

    def test_host_and_core_share_one_live_memory_store(self):
        with self.open_core() as core:
            record = core.memory.remember("item", "color", "blue")
            store = core.memory_store
            self.assertEqual(store.get(record.memory_id), record)
            store.expire(record.memory_id)
            self.assertEqual(core.memory.recall("blue"), [])
            self.assertEqual(core.context.compile(query="blue").memories, [])
        with self.assertRaises(AgentCoreError):
            _ = core.memory_store

    def test_events_append_and_verify(self):
        with self.open_core() as core:
            first = core.events.append("/agent/events", "core.started", {"v": 1})
            second = core.events.append("/agent/events", "core.ready", {"v": 2})
            self.assertLess(getattr(first, "sequence", 0), getattr(second, "sequence", 0))
            self.assertTrue(core.events.verify("/agent/events"))
            self.assertEqual(core.events.count("/agent/events"), 2)

    def test_context_respects_event_limit_above_twenty(self):
        with self.open_core() as core:
            for i in range(23):
                core.events.append("progress", "step", {"index": i})
            ctx = core.context.compile(event_limit=22)
            self.assertEqual([e["payload"]["index"] for e in ctx.recent_events], list(range(22)))
            self.assertEqual(core.snapshot()["event_topics"], ["progress"])

    def test_context_compiles_for_device_and_task(self):
        with self.open_core() as core:
            core.devices.register("device.desktop.main", capabilities=["file.read"],
                                  activate=True)
            core.memory.remember("user", "prefers", "compact_tables", "偏好紧凑表格")
            context = core.context.compile(device_id="device.desktop.main",
                                           query="紧凑")
            payload = context.to_dict()
            self.assertEqual(payload["agent_id"], core.identity.agent_id)
            self.assertEqual(payload["device_id"], "device.desktop.main")
            self.assertTrue(any("compact_tables" in str(m) for m in payload["memories"]))
            self.assertGreater(context.token_estimate(), 0)

    def test_state_survives_close_and_reopen(self):
        with self.open_core() as core:
            agent_id = core.identity.agent_id
            continuity = core.identity.continuity_id
            core.devices.register("device.desktop.main", capabilities=["file.read"],
                                  activate=True)
            task = core.tasks.create("read",
                                     [{"step_id": "read", "capability": "file.read"}])
            task_id = task.task_id
            core.memory.remember("user", "prefers", "compact_tables", "偏好紧凑表格")
            core.events.append("/agent/events", "core.marked", {"v": 1})

        with self.open_core() as core:
            self.assertEqual(core.identity.agent_id, agent_id)
            self.assertEqual(core.identity.continuity_id, continuity)
            self.assertEqual(core.tasks.get(task_id).task_id, task_id)
            self.assertEqual([d.device_id for d in core.devices.list()],
                             ["device.desktop.main"])
            self.assertEqual(len(core.memory.list()), 1)
            self.assertGreaterEqual(core.events.last_seq("/agent/events"), 1)

    def test_borrowed_disk_is_not_closed_by_the_core(self):
        from pyvdisk.infrastructure.disk import DataDisk

        DataDisk.create(self.path, 8 * 1024 * 1024).close()
        disk = DataDisk(self.path)
        disk.mount()
        try:
            core = AgentCore.open(disk=disk, config=AgentCoreConfig(
                display_name="Echo", auto_create=False))
            core.close()
            self.assertTrue(disk.mounted, "core must not close a borrowed disk")
        finally:
            disk.close()

    def test_set_intent_requires_identity_and_persists(self):
        with self.open_core() as core:
            intent = core.set_intent("read the report", priority=70)
            self.assertEqual(intent.agent_id, core.identity.agent_id)
            self.assertEqual(core.intent.goal, "read the report")

    def test_snapshot_reports_state_without_network(self):
        with self.open_core() as core:
            snapshot = core.snapshot()
            self.assertIn("identity", snapshot)
            self.assertIn("devices", snapshot)
            self.assertIn("config", snapshot)
            self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "agent.vdisk.lock")))


if __name__ == "__main__":
    unittest.main()
