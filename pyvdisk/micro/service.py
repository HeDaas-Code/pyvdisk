"""Execution service contract for the micro-system.

It joins the protocol request/result values with the durable pieces that already
exist in PyVDisk: ``RunStateStore``, ``DurableQueue`` and an executor backend.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import replace
from typing import Any, Dict, Optional

from ..infrastructure import DurableQueue, RunStateStore
from .errors import ErrorCode, MSError
from .executors.vscript import VScriptExecutor
from .manifest import ProgramManifest
from .objects import Capability, Rights
from .protocol import ExecutionLimits, ExecutionRequest, ExecutionResult

_TERMINAL = {"succeeded", "failed", "cancelled"}
_STATE_FOR_RESULT = {
    "succeeded": "succeeded",
    "failed": "failed",
    "timed_out": "failed",
    "cancelled": "cancelled",
}


class MicroExecutionService:
    """Submit, run and observe micro-system executions."""

    def __init__(
        self,
        *,
        data_disk=None,
        checkpoint_store=None,
        queue=None,
        run_state=None,
        executor=None,
    ):
        if checkpoint_store is None and data_disk is not None:
            checkpoint_store = data_disk.checkpoints
        if queue is None and checkpoint_store is not None:
            queue = DurableQueue(checkpoint_store)
        self.data_disk = data_disk
        self.queue = queue
        self.run_state = run_state or (
            RunStateStore(checkpoint_store) if checkpoint_store is not None else None
        )
        self.executor = executor or VScriptExecutor(data_disk=data_disk)
        self._results = {}  # type: Dict[str, ExecutionResult]

    def _manifest(self, request):
        # type: (ExecutionRequest) -> ProgramManifest
        return ProgramManifest(
            program_id=request.program_id,
            format=request.format,
            architecture="host",
            abi="ms-abi-1",
            entry="<request>",
            runtime="vscript",
            runtime_version="0.1",
        )

    def _record_result(self, run_id, result):
        # type: (str, ExecutionResult) -> None
        self._results[run_id] = result
        if self.run_state is None:
            return
        record = self.run_state.get(run_id)
        if record is None or record.status in _TERMINAL:
            return
        target = _STATE_FOR_RESULT.get(result.status, "failed")
        if target == "succeeded":
            self.run_state.transition(run_id, "succeeded", result_ref=result.as_dict())
        elif target == "cancelled":
            self.run_state.transition(run_id, "cancelled", result_ref=result.as_dict())
        else:
            self.run_state.transition(run_id, "failed", error_ref=result.error or result.status)

    def _run_id(self, request):
        return request.run_id or uuid.uuid4().hex

    def submit(self, request, manifest=None):
        # type: (ExecutionRequest, Optional[ProgramManifest]) -> ExecutionResult
        manifest = manifest or self._manifest(request)
        run_id = self._run_id(request)
        operation_id = request.operation_id or uuid.uuid4().hex
        request = replace(request, run_id=run_id, operation_id=operation_id)
        if self.run_state is not None:
            record = self.run_state.create(run_id, idempotency_key=operation_id)
            if record.status in _TERMINAL:
                if isinstance(record.result_ref, dict):
                    return ExecutionResult(**record.result_ref)
                return ExecutionResult(
                    run_id=run_id,
                    operation_id=operation_id,
                    status=record.status,
                    exit_code=0 if record.status == "succeeded" else 1,
                    error=str(record.error_ref or ""),
                )
            if record.status == "running":
                raise MSError(ErrorCode.MS_EBUSY, "run is already running", detail={"run_id": run_id})
            self.run_state.transition(run_id, "running", expected_version=record.version)
        result = replace(self.executor.submit(manifest, request), run_id=run_id, operation_id=operation_id)
        self._record_result(run_id, result)
        return result

    def _payload(self, request, run_id, operation_id):
        payload = {
            "kind": "vscript",
            "run_id": run_id,
            "operation_id": operation_id,
            "program_id": request.program_id,
            "format": request.format,
            "source": request.source,
            "parameters": dict(request.parameters or {}),
            "env": dict(request.env or {}),
            "cwd": request.cwd,
            "argv": list(request.argv or ()),
            "limits": request.limits.as_dict(),
            "capabilities": [
                {"resource": str(item.resource), "operations": int(item.operations)}
                for item in request.capabilities
            ],
        }
        try:
            json.dumps(payload)
        except (TypeError, ValueError) as exc:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "execution request is not serialisable",
                detail={"error": repr(exc)},
            )
        return payload

    def enqueue(self, request, manifest=None):
        # type: (ExecutionRequest, Optional[ProgramManifest]) -> str
        if self.queue is None:
            raise MSError(ErrorCode.MS_EINVAL, "queued execution is not configured")
        run_id = self._run_id(request)
        operation_id = request.operation_id or uuid.uuid4().hex
        payload = self._payload(request, run_id, operation_id)
        task = self.queue.enqueue(
            payload,
            idempotency_key=operation_id or None,
            operation_id=operation_id,
        )
        if self.run_state is not None:
            self.run_state.create(run_id, idempotency_key=operation_id)
        return task.id

    def _request_from_payload(self, payload):
        limits = ExecutionLimits(**dict(payload.get("limits") or {}))
        capabilities = tuple(
            Capability(resource=item["resource"], operations=Rights(int(item["operations"])))
            for item in payload.get("capabilities", ())
        )
        return ExecutionRequest(
            program_id=payload.get("program_id", ""),
            format=payload.get("format", "vscript"),
            operation_id=payload.get("operation_id", ""),
            run_id=payload.get("run_id", ""),
            source=payload.get("source", ""),
            argv=tuple(payload.get("argv", ())),
            parameters=dict(payload.get("parameters") or {}),
            env=dict(payload.get("env") or {}),
            cwd=payload.get("cwd", "/"),
            limits=limits,
            capabilities=capabilities,
        )

    def run_next(self):
        # type: () -> Optional[ExecutionResult]
        if self.queue is None:
            raise MSError(ErrorCode.MS_EINVAL, "queued execution is not configured")
        task = self.queue.claim()
        if task is None:
            return None
        payload = task.payload or {}
        request = self._request_from_payload(payload)
        manifest = self._manifest(request)
        run_id = request.run_id or task.id
        if self.run_state is not None:
            record = self.run_state.create(run_id, idempotency_key=request.operation_id or None)
            if record.status == "pending":
                self.run_state.transition(run_id, "running", expected_version=record.version)
        result = replace(
            self.executor.submit(manifest, request),
            run_id=run_id,
            operation_id=request.operation_id,
        )
        if result.status == "succeeded":
            self.queue.complete(task.id, result.as_dict(), lease_id=task.lease_id)
            self._record_result(run_id, result)
        else:
            queued = self.queue.fail(task.id, result.error or result.status, retry=True, lease_id=task.lease_id)
            if self.run_state is not None:
                record = self.run_state.get(run_id)
                if record is not None and record.status == "running":
                    if queued.status == "queued":
                        self.run_state.transition(run_id, "pending")
                    else:
                        self.run_state.transition(run_id, "failed", error_ref=result.error or result.status)
            self._results[run_id] = result
        return result

    def status(self, run_id):
        # type: (str) -> Dict[str, Any]
        if self.run_state is None:
            raise MSError(ErrorCode.MS_ENOSYS, "run state is not configured")
        record = self.run_state.get(run_id)
        if record is None:
            raise MSError(ErrorCode.MS_ENOENT, "unknown run", detail={"run_id": run_id})
        return {
            "run_id": record.run_id,
            "status": record.status,
            "attempt": record.attempt,
            "result": record.result_ref,
            "error": record.error_ref,
            "version": record.version,
        }

    def cancel(self, run_id):
        # type: (str) -> Dict[str, Any]
        if self.run_state is None:
            raise MSError(ErrorCode.MS_ENOSYS, "run state is not configured")
        record = self.run_state.get(run_id)
        if record is None:
            raise MSError(ErrorCode.MS_ENOENT, "unknown run", detail={"run_id": run_id})
        if record.status == "running":
            self.run_state.transition(run_id, "cancelled")
        if self.queue is not None:
            for task in self.queue.list():
                payload = task.payload if isinstance(task.payload, dict) else {}
                if payload.get("run_id") == run_id and task.status in ("queued", "running"):
                    self.queue.cancel(task.id)
        return self.status(run_id)

    def logs(self, run_id):
        # type: (str) -> Dict[str, str]
        result = self._results.get(run_id)
        if result is None:
            record = self.run_state.get(run_id) if self.run_state is not None else None
            payload = record.result_ref if record is not None and isinstance(record.result_ref, dict) else {}
            return {"stdout": payload.get("stdout", ""), "stderr": payload.get("stderr", "")}
        return {"stdout": result.stdout, "stderr": result.stderr}

    def inspect(self, run_id):
        # type: (str) -> Dict[str, Any]
        state = self.status(run_id)
        state["logs"] = self.logs(run_id)
        return state

    def checkpoint(self, run_id):
        # type: (str) -> Dict[str, Any]
        raise MSError(ErrorCode.MS_ENOSYS, "checkpoint arrives with the WASM backend", detail={"run_id": run_id})

    def resume(self, run_id, mode="result"):
        # type: (str, str) -> Dict[str, Any]
        raise MSError(ErrorCode.MS_ENOSYS, "resume arrives with the WASM backend", detail={"run_id": run_id})
