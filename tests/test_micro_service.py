"""Micro execution service: run state, queue and idempotency."""
from __future__ import annotations

import pytest

from pyvdisk.infrastructure import CheckpointStore
from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.protocol import ExecutionRequest
from pyvdisk.micro.service import MicroExecutionService

SOURCE = 'language "1.0"; print("service-ok");'


def _service(tmp_path):
    store = CheckpointStore(backend="host", path=tmp_path / "checkpoints.json")
    return MicroExecutionService(checkpoint_store=store)


def test_submit_records_run_state(tmp_path):
    service = _service(tmp_path)
    result = service.submit(ExecutionRequest(program_id="demo", source=SOURCE))
    assert result.status == "succeeded"
    assert result.stdout.strip() == "service-ok"
    state = service.status(result.run_id)
    assert state["status"] == "succeeded"
    assert state["result"]["stdout"].strip() == "service-ok"
    assert service.logs(result.run_id)["stdout"].strip() == "service-ok"


def test_submit_is_idempotent_by_operation_id(tmp_path):
    service = _service(tmp_path)
    request = ExecutionRequest(
        program_id="demo",
        operation_id="op-1",
        run_id="run-1",
        source=SOURCE,
    )
    first = service.submit(request)
    second = service.submit(request)
    assert first.run_id == second.run_id
    assert second.status == "succeeded"


def test_queue_round_trip(tmp_path):
    service = _service(tmp_path)
    task_id = service.enqueue(
        ExecutionRequest(program_id="demo", operation_id="op-q", source=SOURCE)
    )
    assert task_id
    result = service.run_next()
    assert result is not None and result.status == "succeeded"
    assert service.run_next() is None
    task = service.queue.get(task_id)
    assert task.status == "succeeded"
    assert service.status(result.run_id)["status"] == "succeeded"


def test_enqueue_requires_queue_configuration():
    service = MicroExecutionService()
    with pytest.raises(MSError) as info:
        service.enqueue(ExecutionRequest(program_id="demo", source=SOURCE))
    assert info.value.code is ErrorCode.MS_EINVAL


def test_cancel_transitions_running_run(tmp_path):
    service = _service(tmp_path)
    record = service.run_state.create("run-cancel")
    service.run_state.transition("run-cancel", "running", expected_version=record.version)
    state = service.cancel("run-cancel")
    assert state["status"] == "cancelled"


def test_checkpoint_is_explicitly_unsupported(tmp_path):
    service = _service(tmp_path)
    with pytest.raises(MSError) as info:
        service.checkpoint("run-1")
    assert info.value.code is ErrorCode.MS_ENOSYS
