"""Unit tests for pyvdisk.runtime.tasks (Agent Core task runtime)."""
import unittest

from pyvdisk.core.records import RunAttempt, TaskRecord, TaskStep
from pyvdisk.runtime.tasks import (
    InMemoryTaskStore,
    TaskRuntime,
    TaskRuntimeError,
    TaskStore,
)


def make_step(step_id, depends_on=(), **kwargs):
    return TaskStep(
        step_id=step_id,
        capability=kwargs.pop("capability", "cap." + step_id),
        depends_on=list(depends_on),
        **kwargs
    )


class InMemoryTaskStoreTests(unittest.TestCase):
    def test_implements_protocol_and_roundtrips(self):
        store = InMemoryTaskStore()
        self.assertIsInstance(store, TaskStore)
        task = TaskRecord(agent_id="a", task_id="t1", goal="g", steps=[make_step("s1")])
        saved = store.save_task(task)
        self.assertEqual(saved.task_id, "t1")
        self.assertEqual(store.get_task("t1").goal, "g")
        self.assertIsNone(store.get_task("missing"))
        self.assertEqual([t.task_id for t in store.list_tasks()], ["t1"])
        self.assertEqual(store.list_tasks(status="running"), [])

        run = RunAttempt(run_id="r1", task_id="t1", step_id="s1")
        store.save_run(run)
        self.assertEqual(store.get_run("r1").step_id, "s1")
        self.assertIsNone(store.get_run("nope"))
        self.assertEqual([r.run_id for r in store.list_runs(task_id="t1")], ["r1"])
        self.assertEqual([r.run_id for r in store.list_runs(task_id="t2")], [])

    def test_returns_defensive_copies(self):
        store = InMemoryTaskStore()
        store.save_task(TaskRecord(agent_id="a", task_id="t1", goal="g"))
        fetched = store.get_task("t1")
        fetched.goal = "mutated"
        self.assertEqual(store.get_task("t1").goal, "g")
        listed = store.list_tasks()[0]
        listed.status = "failed"
        self.assertEqual(store.get_task("t1").status, "created")

    def test_rejects_wrong_types_and_invalid_records(self):
        store = InMemoryTaskStore()
        with self.assertRaises(TaskRuntimeError):
            store.save_task("not-a-task")
        with self.assertRaises(TaskRuntimeError):
            store.save_run({"run_id": "r1"})
        with self.assertRaises(TaskRuntimeError):
            store.save_task(TaskRecord(agent_id="a", task_id="t1", goal=""))


class TaskCreationTests(unittest.TestCase):
    def setUp(self):
        self.rt = TaskRuntime(InMemoryTaskStore())

    def test_create_defaults_and_persist(self):
        task = self.rt.create_task(
            "agent-1", "ship it", [make_step("a"), make_step("b", ["a"])],
            priority=10, task_id="task-1")
        self.assertEqual(task.task_id, "task-1")
        self.assertEqual(task.status, "created")
        self.assertEqual(task.priority, 10)
        self.assertEqual(task.version, 1)
        self.assertEqual([s.status for s in task.steps], ["pending", "pending"])
        self.assertEqual(self.rt.get("task-1").goal, "ship it")
        self.assertEqual(len(self.rt.store.list_tasks()), 1)

    def test_create_generates_id_and_uses_step_target_device(self):
        task = self.rt.create_task(
            "agent-1", "g", [make_step("a", target_device="phone")])
        self.assertTrue(task.task_id.startswith("task-"))
        self.assertEqual(task.steps[0].target_device, "phone")

    def test_duplicate_step_ids_rejected(self):
        with self.assertRaises(TaskRuntimeError):
            self.rt.create_task("a", "g", [make_step("a"), make_step("a")])
        self.assertEqual(self.rt.store.list_tasks(), [])

    def test_unknown_dependency_rejected(self):
        with self.assertRaises(TaskRuntimeError):
            self.rt.create_task("a", "g", [make_step("a", ["ghost"])])
        self.assertEqual(self.rt.store.list_tasks(), [])

    def test_cycle_rejected(self):
        with self.assertRaises(TaskRuntimeError):
            self.rt.create_task("a", "g", [make_step("a", ["b"]), make_step("b", ["a"])])
        self.assertEqual(self.rt.store.list_tasks(), [])

    def test_empty_identifiers_rejected(self):
        for agent_id, goal in (("", "g"), ("a", ""), ("a", "   ")):
            with self.assertRaises(TaskRuntimeError):
                self.rt.create_task(agent_id, goal, [])
        self.assertEqual(self.rt.store.list_tasks(), [])

    def test_priority_bounds_and_duplicate_id_rejected(self):
        with self.assertRaises(TaskRuntimeError):
            self.rt.create_task("a", "g", [], priority=101)
        with self.assertRaises(TaskRuntimeError):
            self.rt.create_task("a", "g", [], priority=-1)
        self.rt.create_task("a", "g", [], task_id="dup")
        with self.assertRaises(TaskRuntimeError):
            self.rt.create_task("a", "g", [], task_id="dup")


class TaskLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryTaskStore()
        self.rt = TaskRuntime(self.store)

    def _task(self, steps=None, **kwargs):
        return self.rt.create_task(
            "agent-1", "goal", steps if steps is not None else [make_step("a")],
            task_id=kwargs.pop("task_id", "task-1"), **kwargs)

    def test_plan_then_start(self):
        self._task()
        planned = self.rt.plan("task-1")
        self.assertEqual(planned.status, "planned")
        self.assertEqual(planned.version, 2)
        running = self.rt.start("task-1")
        self.assertEqual(running.status, "running")
        self.assertEqual(running.version, 3)
        self.assertEqual(self.rt.get("task-1").status, "running")

    def test_illegal_transition_raises_and_preserves_task(self):
        self._task()
        before = self.rt.get("task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.start("task-1")  # created -> running is illegal
        after = self.rt.get("task-1")
        self.assertEqual(after.status, "created")
        self.assertEqual(after.version, before.version)

        self.rt.plan("task-1")
        self.rt.start("task-1")
        self.rt.complete("task-1")
        snapshot = self.rt.get("task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.cancel("task-1")  # completed is terminal
        self.assertEqual(self.rt.get("task-1").status, "completed")
        self.assertEqual(self.rt.get("task-1").version, snapshot.version)

    def test_unknown_task_operations_raise(self):
        for call in (
            lambda: self.rt.get("ghost"),
            lambda: self.rt.plan("ghost"),
            lambda: self.rt.start("ghost"),
            lambda: self.rt.complete("ghost"),
            lambda: self.rt.fail("ghost"),
            lambda: self.rt.cancel("ghost"),
            lambda: self.rt.recover("ghost"),
            lambda: self.rt.ready_steps("ghost"),
            lambda: self.rt.snapshot("ghost"),
            lambda: self.rt.begin_step("ghost", "a"),
        ):
            with self.assertRaises(TaskRuntimeError):
                call()

    def test_fail_and_cancel_from_planned(self):
        self._task()
        self.rt.plan("task-1")
        self.assertEqual(self.rt.fail("task-1", "boom").status, "failed")
        self.assertEqual(self.rt.get("task-1").source_event, "boom")

        self._task(task_id="task-2")
        self.rt.plan("task-2")
        self.assertEqual(self.rt.cancel("task-2").status, "cancelled")

    def test_dependency_order_governs_ready_steps(self):
        self._task(steps=[make_step("a"), make_step("b", ["a"]), make_step("c")])
        self.assertEqual([s.step_id for s in self.rt.ready_steps("task-1")], ["a", "c"])
        self.rt.plan("task-1")
        self.rt.start("task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.begin_step("task-1", "b")
        self.rt.begin_step("task-1", "a")
        self.assertEqual(self.rt.get("task-1").steps[0].status, "running")
        self.assertEqual([s.step_id for s in self.rt.ready_steps("task-1")], ["c"])
        self.rt.complete_step("task-1", "a")
        self.assertEqual([s.step_id for s in self.rt.ready_steps("task-1")], ["b", "c"])

    def test_complete_step_requires_running_step(self):
        self._task()
        self.rt.plan("task-1")
        self.rt.start("task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.complete_step("task-1", "a")  # never begun
        with self.assertRaises(TaskRuntimeError):
            self.rt.complete_step("task-1", "ghost")


class StepRunTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryTaskStore()
        self.rt = TaskRuntime(self.store)

    def _started_task(self, **step_kwargs):
        self.rt.create_task(
            "agent-1", "goal", [make_step("a", **step_kwargs)], task_id="task-1")
        self.rt.plan("task-1")
        return self.rt.start("task-1")

    def test_begin_step_creates_running_run(self):
        self._started_task()
        run = self.rt.begin_step("task-1", "a", device_id="phone")
        self.assertEqual(run.status, "running")
        self.assertEqual(run.attempt, 1)
        self.assertEqual(run.task_id, "task-1")
        self.assertEqual(run.step_id, "a")
        self.assertEqual(run.device_id, "phone")
        self.assertIsNotNone(run.request_id)
        self.assertIsNotNone(run.started_at_ns)

        task = self.rt.get("task-1")
        self.assertEqual(task.steps[0].status, "running")
        self.assertEqual(task.steps[0].run_id, run.run_id)
        self.assertEqual(task.steps[0].attempts, 1)
        self.assertEqual(self.store.get_run(run.run_id).status, "running")

    def test_begin_step_requires_running_task(self):
        self.rt.create_task("agent-1", "goal", [make_step("a")], task_id="task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.begin_step("task-1", "a")
        self.rt.plan("task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.begin_step("task-1", "a")

    def test_complete_step_marks_run_succeeded(self):
        self._started_task()
        run = self.rt.begin_step("task-1", "a")
        task = self.rt.complete_step("task-1", "a", output_ref="/out/a.json")
        self.assertEqual(task.steps[0].status, "succeeded")
        self.assertEqual(task.steps[0].output_ref, "/out/a.json")
        self.assertEqual(task.status, "completed")
        stored = self.store.get_run(run.run_id)
        self.assertEqual(stored.status, "succeeded")
        self.assertEqual(stored.result_ref, "/out/a.json")
        self.assertIsNotNone(stored.finished_at_ns)

    def test_duplicate_complete_raises(self):
        self._started_task()
        self.rt.begin_step("task-1", "a")
        self.rt.complete_step("task-1", "a")
        with self.assertRaises(TaskRuntimeError):
            self.rt.complete_step("task-1", "a")

    def test_full_chain_auto_completes(self):
        self.rt.create_task(
            "agent-1", "goal", [make_step("a"), make_step("b", ["a"])], task_id="task-1")
        self.rt.plan("task-1")
        self.rt.start("task-1")
        self.rt.begin_step("task-1", "a")
        self.assertEqual(self.rt.complete_step("task-1", "a").status, "running")
        self.rt.begin_step("task-1", "b")
        task = self.rt.complete_step("task-1", "b")
        self.assertEqual(task.status, "completed")
        self.assertEqual([s.status for s in task.steps], ["succeeded", "succeeded"])
        runs = self.store.list_runs(task_id="task-1")
        self.assertEqual(len(runs), 2)
        self.assertEqual([r.status for r in runs], ["succeeded", "succeeded"])
        self.assertEqual([r.attempt for r in runs], [1, 1])

    def test_skipped_steps_count_as_done(self):
        self.rt.create_task(
            "agent-1", "goal", [make_step("a"), make_step("b", ["a"])], task_id="task-1")
        self.rt.plan("task-1")
        self.rt.start("task-1")
        task = self.rt.get("task-1")
        skipped = TaskStep.from_dict(task.steps[1].to_dict())
        skipped.status = "skipped"
        self.store.save_task(task.with_step(skipped))
        self.rt.begin_step("task-1", "a")
        self.assertEqual(self.rt.complete_step("task-1", "a").status, "completed")

    def test_retry_until_limit_then_fail(self):
        self._started_task(max_retries=2)
        for attempt in (1, 2):
            run = self.rt.begin_step("task-1", "a")
            self.assertEqual(run.attempt, attempt)
            task = self.rt.fail_step("task-1", "a", error_ref="err-{0}".format(attempt))
            self.assertEqual(task.status, "running")
            self.assertEqual(task.steps[0].status, "pending")
            self.assertIsNone(task.steps[0].run_id)
            self.assertEqual(task.steps[0].attempts, attempt)

        run = self.rt.begin_step("task-1", "a")
        self.assertEqual(run.attempt, 3)
        task = self.rt.fail_step("task-1", "a", error_ref="err-final")
        self.assertEqual(task.status, "failed")
        self.assertEqual(task.steps[0].status, "failed")
        self.assertEqual(task.steps[0].attempts, 3)
        failed_runs = [r for r in self.store.list_runs(task_id="task-1") if r.status == "failed"]
        self.assertEqual(len(failed_runs), 3)
        self.assertEqual(failed_runs[-1].error_ref, "err-final")
        self.assertIsNotNone(failed_runs[-1].finished_at_ns)

    def test_fail_without_retry_fails_immediately(self):
        self._started_task(max_retries=5)
        self.rt.begin_step("task-1", "a")
        task = self.rt.fail_step("task-1", "a", error_ref="bad", retry=False)
        self.assertEqual(task.status, "failed")
        self.assertEqual(task.steps[0].status, "failed")

    def test_fail_requires_running_step(self):
        self._started_task()
        with self.assertRaises(TaskRuntimeError):
            self.rt.fail_step("task-1", "a")
        self.rt.begin_step("task-1", "a")
        self.rt.complete_step("task-1", "a")
        with self.assertRaises(TaskRuntimeError):
            self.rt.fail_step("task-1", "a")

    def test_idempotency_key_returns_existing_run(self):
        self._started_task()
        first = self.rt.begin_step("task-1", "a", idempotency_key="key-1")
        assert isinstance(first, RunAttempt)
        second = self.rt.begin_step("task-1", "a", idempotency_key="key-1")
        self.assertEqual(second.run_id, first.run_id)
        self.assertEqual(second.attempt, first.attempt)
        self.assertEqual(len(self.store.list_runs(task_id="task-1")), 1)
        self.assertEqual(self.rt.get("task-1").steps[0].attempts, 1)

    def test_idempotency_key_survives_retry_window(self):
        self._started_task()
        first = self.rt.begin_step("task-1", "a", idempotency_key="key-1")
        self.rt.fail_step("task-1", "a", error_ref="boom")
        replay = self.rt.begin_step("task-1", "a", idempotency_key="key-1")
        self.assertEqual(replay.run_id, first.run_id)
        self.assertEqual(replay.status, "failed")
        self.assertEqual(len(self.store.list_runs(task_id="task-1")), 1)
        self.assertEqual(self.rt.get("task-1").steps[0].attempts, 1)

    def test_runs_helper_lists_task_runs(self):
        self._started_task()
        self.rt.begin_step("task-1", "a")
        self.rt.fail_step("task-1", "a")
        self.rt.begin_step("task-1", "a")
        runs = self.rt.runs("task-1")
        self.assertEqual([r.attempt for r in runs], [1, 2])
        self.assertEqual([r.status for r in runs], ["failed", "running"])


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryTaskStore()
        self.rt = TaskRuntime(self.store)

    def _running_task(self):
        self.rt.create_task(
            "agent-1", "goal",
            [make_step("a", max_retries=3), make_step("b", ["a"])],
            task_id="task-1")
        self.rt.plan("task-1")
        return self.rt.start("task-1")

    def test_recover_interrupted_run_and_step(self):
        self._running_task()
        run = self.rt.begin_step("task-1", "a", device_id="phone")
        task = self.rt.recover("task-1")
        self.assertEqual(task.status, "running")
        self.assertEqual(task.steps[0].status, "pending")
        self.assertEqual(task.steps[0].attempts, 1)
        self.assertIsNone(task.steps[0].run_id)
        stored = self.store.get_run(run.run_id)
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.error_ref, "interrupted")
        self.assertIsNotNone(stored.finished_at_ns)

        retried = self.rt.begin_step("task-1", "a")
        self.assertEqual(retried.attempt, 2)
        self.assertEqual(self.rt.get("task-1").steps[0].attempts, 2)

    def test_recover_failed_task_passes_through_recovering(self):
        self.rt.create_task("agent-1", "goal", [make_step("a")], task_id="task-1")
        self.rt.plan("task-1")
        self.rt.fail("task-1", "boom")
        failed = self.rt.get("task-1")
        task = self.rt.recover("task-1")
        self.assertEqual(task.status, "running")
        self.assertEqual(task.version, failed.version + 2)

    def test_recover_recovering_task(self):
        self._running_task()
        running = self.rt.get("task-1")
        recovering = running.transition("recovering")
        self.store.save_task(recovering)
        task = self.rt.recover("task-1")
        self.assertEqual(task.status, "running")
        self.assertEqual(task.version, recovering.version + 1)

    def test_recover_after_fail_with_active_run(self):
        self._running_task()
        run = self.rt.begin_step("task-1", "a")
        self.rt.fail("task-1", "operator abort")
        task = self.rt.recover("task-1")
        self.assertEqual(task.status, "running")
        self.assertEqual(task.steps[0].status, "pending")
        self.assertEqual(self.store.get_run(run.run_id).status, "failed")
        self.assertEqual(self.store.get_run(run.run_id).error_ref, "interrupted")

    def test_recover_rejects_created_task(self):
        self.rt.create_task("agent-1", "goal", [make_step("a")], task_id="task-1")
        before = self.rt.get("task-1")
        with self.assertRaises(TaskRuntimeError):
            self.rt.recover("task-1")
        after = self.rt.get("task-1")
        self.assertEqual(after.status, "created")
        self.assertEqual(after.version, before.version)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryTaskStore()
        self.rt = TaskRuntime(self.store)
        self.rt.create_task(
            "agent-1", "goal",
            [make_step("a"), make_step("b", ["a"]), make_step("c")],
            task_id="task-1")

    def test_snapshot_fields_before_start(self):
        snap = self.rt.snapshot("task-1")
        self.assertEqual(snap["task_id"], "task-1")
        self.assertEqual(snap["status"], "created")
        self.assertEqual(snap["steps_total"], 3)
        self.assertEqual(snap["step_counts"]["pending"], 3)
        self.assertEqual(snap["step_counts"]["succeeded"], 0)
        self.assertEqual(snap["run_counts"]["running"], 0)
        self.assertEqual(snap["runs_total"], 0)
        self.assertEqual(sorted(snap["ready_steps"]), ["a", "c"])
        self.assertIsNone(snap["checkpoint"])

    def test_snapshot_tracks_step_and_run_counts(self):
        self.rt.plan("task-1")
        self.rt.start("task-1")
        self.rt.begin_step("task-1", "a")
        snap = self.rt.snapshot("task-1")
        self.assertEqual(snap["status"], "running")
        self.assertEqual(snap["step_counts"]["running"], 1)
        self.assertEqual(snap["step_counts"]["pending"], 2)
        self.assertEqual(snap["run_counts"]["running"], 1)
        self.assertEqual(snap["runs_total"], 1)
        self.assertEqual(snap["ready_steps"], ["c"])

        self.rt.complete_step("task-1", "a")
        self.rt.begin_step("task-1", "c")
        self.rt.fail_step("task-1", "c", error_ref="x")
        snap = self.rt.snapshot("task-1")
        self.assertEqual(snap["step_counts"]["succeeded"], 1)
        self.assertEqual(snap["step_counts"]["pending"], 2)  # b and retried c
        self.assertEqual(snap["step_counts"]["running"], 0)
        self.assertEqual(snap["run_counts"]["succeeded"], 1)
        self.assertEqual(snap["run_counts"]["failed"], 1)
        self.assertEqual(snap["runs_total"], 2)
        self.assertEqual(snap["ready_steps"], ["b", "c"])

    def test_snapshot_reads_checkpoint(self):
        task = self.rt.get("task-1")
        task.checkpoint = "step-a:done"
        self.store.save_task(task)
        self.assertEqual(self.rt.snapshot("task-1")["checkpoint"], "step-a:done")


if __name__ == "__main__":
    unittest.main()
