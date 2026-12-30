"""Host-managed task graphs on the public API. No model or transport required."""
import pytest

from pyvdisk.agent import AgentCore
from pyvdisk.agent_backends import InMemoryBackend
from pyvdisk.runtime.tasks import TaskRuntimeError


@pytest.fixture
def tasks():
    with AgentCore.open(backend=InMemoryBackend()) as core:
        api = core.tasks
        api.create("collect", [{"step_id": "a", "capability": "read"}],
                   task_id="t", checkpoint="initial")
        api.plan("t")
        api.start("t")
        yield api


def test_paused_step_settles_and_host_extends_plan(tasks):
    tasks.begin_step("t", "a")
    tasks.save_checkpoint("t", "pause", expected_version=tasks.get("t").version, status="waiting")
    paused = tasks.complete_step("t", "a", "ref", auto_complete=False, checkpoint="evidence")
    assert paused.status == "waiting"
    assert paused.checkpoint == "evidence"
    assert paused.steps[0].output_ref == "ref"
    tasks.save_checkpoint("t", "resume", expected_version=paused.version, status="running",
                          append_steps=[{"step_id": "b", "capability": "write", "depends_on": ["a"]}])
    tasks.begin_step("t", "b")
    work = tasks.complete_step("t", "b", auto_complete=False, checkpoint="review")
    assert work.status == "running"
    done = tasks.save_checkpoint("t", "done", expected_version=work.version, status="completed")
    assert done.status == "completed"
    with pytest.raises(TaskRuntimeError):
        tasks.save_checkpoint("t", "late", expected_version=done.version)


def test_invalid_checkpoint_preserves_graph_and_version(tasks):
    original = tasks.get("t")
    for changes in ({"status": "completed"}, {"status": "created"},
                    {"append_steps": [{"step_id": "a", "capability": "read"}]},
                    {"append_steps": [{"step_id": "b", "capability": "x", "status": "succeeded"}]}):
        with pytest.raises(TaskRuntimeError):
            tasks.save_checkpoint("t", "bad", expected_version=original.version, **changes)
        assert tasks.get("t") == original
    tasks.save_checkpoint("t", "new", expected_version=original.version)
    with pytest.raises(TaskRuntimeError, match="stale"):
        tasks.save_checkpoint("t", "old", expected_version=original.version)
    assert tasks.get("t").checkpoint == "new"


def test_waiting_failure_and_cancel_settle_active_runs(tasks):
    tasks.begin_step("t", "a")
    tasks.save_checkpoint("t", "pause", expected_version=tasks.get("t").version, status="waiting")
    failed = tasks.fail_step("t", "a", retry=False, checkpoint="invalid")
    assert (failed.status, failed.checkpoint) == ("failed", "invalid")
    assert tasks.snapshot("t")["run_counts"]["failed"] == 1
    tasks.create("cancel", [{"step_id": "a", "capability": "read"}], task_id="u")
    tasks.plan("u")
    tasks.start("u")
    tasks.begin_step("u", "a")
    assert tasks.cancel("u").steps[0].status == "cancelled"
    assert tasks.snapshot("u")["run_counts"]["cancelled"] == 1
