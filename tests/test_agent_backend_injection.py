"""P7: inject a replaceable backend into AgentCore and recover orphan steps.

These tests pin the backend injection contract: ``AgentCore.open(backend=...)``
works without a DataDisk, a borrowed backend is never closed by the Core, two
scoped agents on one backend never collide, and ``TaskRuntime.recover`` resets a
step stuck in ``running`` even when its run is already terminal.
"""
import unittest

from pyvdisk.agent import AgentCore, AgentCoreConfig, AgentCoreError
from pyvdisk.agent_backends import InMemoryBackend, ScopedBackend
from pyvdisk.core.state import CoreState, CoreStateError
from pyvdisk.runtime.tasks import InMemoryTaskStore, TaskRuntime, TaskRuntimeError


class BackendInjectionTests(unittest.TestCase):
    def open_backend_core(self, backend, **cfg):
        config = AgentCoreConfig(display_name="Echo", **cfg)
        return AgentCore.open(backend=backend, config=config)

    def test_open_with_backend_needs_no_disk(self):
        backend = InMemoryBackend()
        with self.open_backend_core(backend) as core:
            self.assertIsNone(core.disk)
            self.assertTrue(core.identity.agent_id)
            core.devices.register("device.desktop.main", capabilities=["file.read"],
                                  activate=True)
            self.assertEqual([d.device_id for d in core.devices.list()],
                             ["device.desktop.main"])

    def test_state_persists_across_reopen_with_same_backend(self):
        backend = InMemoryBackend()
        with self.open_backend_core(backend) as core:
            agent_id = core.identity.agent_id
            continuity = core.identity.continuity_id
            core.devices.register("device.desktop.main", capabilities=["file.read"],
                                  activate=True)
            task = core.tasks.create("read", [{"step_id": "s1", "capability": "file.read"}])
            task_id = task.task_id
            core.memory.remember("user", "prefers", "compact_tables", "偏好紧凑表格")
            core.events.append("/agent/events", "core.marked", {"v": 1})

        again = self.open_backend_core(backend)
        try:
            self.assertEqual(again.identity.agent_id, agent_id)
            self.assertEqual(again.identity.continuity_id, continuity)
            self.assertEqual(again.tasks.get(task_id).task_id, task_id)
            self.assertEqual([d.device_id for d in again.devices.list()],
                             ["device.desktop.main"])
            self.assertEqual(len(again.memory.list()), 1)
            self.assertEqual(again.events.last_seq("/agent/events"), 1)
        finally:
            again.close()

    def test_borrowed_backend_is_not_wiped_or_closed(self):
        backend = InMemoryBackend({"keep": {"n": 1}})
        core = self.open_backend_core(backend)
        core.close()
        self.assertEqual(backend.get("keep"), {"n": 1})

    def test_scoped_backends_keep_two_agents_apart(self):
        root = InMemoryBackend()
        one = self.open_backend_core(ScopedBackend(root, "agent.one"), agent_id="agent.one")
        two = self.open_backend_core(ScopedBackend(root, "agent.two"), agent_id="agent.two")
        try:
            one.memory.remember("user", "prefers", "compact_tables", "one")
            two.memory.remember("user", "prefers", "wide_tables", "two")
            self.assertEqual(len(one.memory.list()), 1)
            self.assertEqual(len(two.memory.list()), 1)
            self.assertEqual(one.memory.list()[0].object, "compact_tables")
            self.assertEqual(two.memory.list()[0].object, "wide_tables")
            # Physical keys carry each scope's prefix.
            self.assertIn("agent.one/__core_identity__", root.keys())
            self.assertIn("agent.two/__core_identity__", root.keys())
        finally:
            one.close()
            two.close()

    def test_open_rejects_mixed_storage_sources(self):
        with self.assertRaises(AgentCoreError):
            AgentCore.open(backend=InMemoryBackend(), disk=object())

    def test_corestate_from_backend_validates_api(self):
        state = CoreState.from_backend(InMemoryBackend())
        self.assertTrue(state.mounted)
        state.close()
        with self.assertRaises(CoreStateError):
            state.load_identity()

    def test_corestate_rejects_backend_without_set(self):
        class _GetOnly:
            def get(self, key, default=None):
                return default

        with self.assertRaises(CoreStateError):
            CoreState.from_backend(_GetOnly())


class OrphanStepRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.rt = TaskRuntime(InMemoryTaskStore())

    def _task(self):
        return self.rt.create_task(
            "a", "read",
            [{"step_id": "s1", "capability": "file.read"}],
            task_id="task-1")

    def test_recover_resets_running_step_even_when_run_is_terminal(self):
        self._task()
        self.rt.plan("task-1")
        self.rt.start("task-1")
        run = self.rt.begin_step("task-1", "s1")
        # Simulate a crash between run settlement and the step update: the run
        # is failed but the step is still marked running.
        stored = self.rt.store.get_run(run.run_id)
        stored.status = "failed"
        stored.error_ref = "boom"
        self.rt.store.save_run(stored)
        self.assertEqual(self.rt.get("task-1").step("s1").status, "running")

        recovered = self.rt.recover("task-1")
        step = recovered.step("s1")
        self.assertEqual(step.status, "pending")
        self.assertIsNone(step.run_id)
        self.assertEqual(step.attempts, 1)
        self.assertEqual([s.step_id for s in self.rt.ready_steps("task-1")], ["s1"])

    def test_recover_still_rejects_unstarted_task(self):
        self._task()
        with self.assertRaises(TaskRuntimeError):
            self.rt.recover("task-1")


if __name__ == "__main__":
    unittest.main()
