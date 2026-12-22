"""VScript executor: the first in-tree SCRIPT backend."""
from __future__ import annotations

import io
import time

from ...vscript import Compiler, Runtime
from ...vscript.errors import CapabilityError, ResourceLimitError, VScriptError
from ...vscript.policy import Capability as VScriptCapability
from ...vscript.policy import Policy
from ...vscript.stdlib import Handle
from ..errors import ErrorCode, MSError
from ..manifest import ProgramManifest
from ..objects import Rights
from ..protocol import ExecutionRequest, ExecutionResult
from ..registry import ExecutorDescriptor, ExecutorKind


class VScriptExecutor:
    """Compiles and runs VScript source inside the process.

    It is deliberately not a sandbox by itself: the script only sees the
    capabilities attached to the request, and its wall/output budgets come from
    ``ExecutionLimits``.
    """

    def __init__(self, data_disk=None, *, compiler=None, runtime_factory=Runtime, audit_sink=None):
        self.data_disk = data_disk
        self.compiler = compiler or Compiler()
        self.runtime_factory = runtime_factory
        self.audit_sink = audit_sink

    def descriptor(self, executor_id="exec-vscript"):
        # type: (str) -> ExecutorDescriptor
        return ExecutorDescriptor(
            executor_id=executor_id,
            kind=ExecutorKind.SCRIPT,
            formats=("vscript",),
            architectures=("host",),
            abi_versions=("ms-abi-1",),
            provided_caps=("cpu.compute", "fs.vdisk"),
            version="0.1",
        )

    def _source(self, manifest, request):
        if request.source:
            return request.source
        if self.data_disk is None:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "request has no inline source and no data disk is attached",
            )
        entry = str(manifest.entry or "")
        if not entry.startswith("/"):
            raise MSError(ErrorCode.MS_EINVAL, "guest entry must be an absolute path", detail={"entry": entry})
        return self.data_disk.fs.read_file(entry).decode("utf-8")

    def _bindings(self, request):
        if self.data_disk is None:
            return {}
        permissions = set()
        for capability in request.capabilities:
            operations = int(getattr(capability, "operations", 0) or 0)
            if operations & int(Rights.READ):
                permissions.add("read")
            if operations & int(Rights.WRITE):
                permissions.add("write")
        if not permissions:
            permissions.add("read")
        return {
            "disk": Handle(
                VScriptCapability("data", "fs", frozenset(permissions), self.data_disk.fs)
            )
        }

    def submit(self, manifest, request):
        # type: (ProgramManifest, ExecutionRequest) -> ExecutionResult
        started = time.monotonic()
        stdout = io.StringIO()
        limits = request.limits
        policy = Policy(
            max_wall_time=max(0.001, float(limits.wall_ms) / 1000.0),
            max_output_bytes=int(limits.output_bytes or 8 * 1024 * 1024),
            max_read_bytes=int(limits.memory_bytes or 256 * 1024 * 1024),
            max_write_bytes=int(limits.memory_bytes or 256 * 1024 * 1024),
        )
        try:
            source = self._source(manifest, request)
            program = self.compiler.compile(source, filename=str(manifest.entry or "<request>"))
            runtime = self.runtime_factory(
                policy=policy,
                compiler=self.compiler,
                stdout=stdout,
                audit_sink=self.audit_sink,
            )
            value = runtime.run(
                program.ast,
                args=dict(request.parameters or {}),
                bindings=self._bindings(request),
                source=source,
                run_id=request.run_id or None,
            )
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status="succeeded",
                exit_code=0,
                stdout=stdout.getvalue(),
                duration_ms=int((time.monotonic() - started) * 1000),
                value=value,
            )
        except ResourceLimitError as exc:
            message = str(exc)
            timed_out = "超时" in message or "timeout" in message.lower()
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status="timed_out" if timed_out else "failed",
                exit_code=124 if timed_out else 1,
                stdout=stdout.getvalue(),
                error=message,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except MSError:
            raise
        except CapabilityError as exc:
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status="failed",
                exit_code=3,
                stdout=stdout.getvalue(),
                error=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except (VScriptError, OSError, ValueError) as exc:
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status="failed",
                exit_code=1,
                stdout=stdout.getvalue(),
                error=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
