"""Host process executor (NATIVE).

This backend runs a real executable on the host. It isolates the working tree
in a temporary directory and passes only the declared environment, but it is not
a CPU sandbox: the capability boundary for native programs is the caller's.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import time
from pathlib import Path

from ..errors import ErrorCode, MSError
from ..manifest import ProgramManifest
from ..protocol import ExecutionRequest, ExecutionResult
from ..registry import ExecutorDescriptor, ExecutorKind


class HostProcessExecutor:
    def __init__(self, data_disk=None):
        self.data_disk = data_disk

    def descriptor(self, executor_id="exec-native"):
        # type: (str) -> ExecutorDescriptor
        return ExecutorDescriptor(
            executor_id=executor_id,
            kind=ExecutorKind.NATIVE,
            formats=("native",),
            architectures=("host",),
            abi_versions=("ms-abi-1",),
            provided_caps=("process.spawn", "fs.vdisk"),
            version="0.1",
        )

    def _command(self, manifest, request):
        command = request.parameters.get("command") or manifest.entry
        if not command:
            raise MSError(ErrorCode.MS_EINVAL, "native executor needs a command or entry")
        if isinstance(command, (list, tuple)):
            return [str(item) for item in command]
        return [str(command)]

    def _artifacts(self, root):
        output = Path(root) / "output"
        if not output.is_dir():
            return ()
        items = []
        for path in sorted(output.rglob("*")):
            if path.is_file():
                data = path.read_bytes()
                items.append(
                    {
                        "path": "/output/" + path.relative_to(output).as_posix(),
                        "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
        return tuple(items)

    def submit(self, manifest, request):
        # type: (ProgramManifest, ExecutionRequest) -> ExecutionResult
        started = time.monotonic()
        command = self._command(manifest, request)
        with tempfile.TemporaryDirectory(prefix="pyvdisk-native-") as root:
            (Path(root) / "output").mkdir(exist_ok=True)
            (Path(root) / "input").mkdir(exist_ok=True)
            for guest_path, text in dict(request.parameters.get("input_files") or {}).items():
                if not str(guest_path).startswith("/input/"):
                    raise MSError(
                        ErrorCode.MS_EINVAL,
                        "input files must live under /input",
                        detail={"path": guest_path},
                    )
                target = Path(root) / str(guest_path).lstrip("/")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(str(text).encode("utf-8"))
            env = dict(os.environ)
            env.update({str(key): str(value) for key, value in dict(request.env or {}).items()})
            workdir = Path(root)
            try:
                completed = subprocess.run(
                    command + [str(item) for item in request.argv],
                    cwd=str(workdir),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=max(0.001, float(request.limits.wall_ms) / 1000.0),
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                return ExecutionResult(
                    run_id=request.run_id,
                    operation_id=request.operation_id,
                    status="timed_out",
                    exit_code=124,
                    stdout=(exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
                    stderr=(exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
                    error="process exceeded wall time",
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            except OSError as exc:
                return ExecutionResult(
                    run_id=request.run_id,
                    operation_id=request.operation_id,
                    status="failed",
                    exit_code=1,
                    error=str(exc),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            status = "succeeded" if completed.returncode == 0 else "failed"
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status=status,
                exit_code=int(completed.returncode),
                stdout=completed.stdout.decode("utf-8", "replace"),
                stderr=completed.stderr.decode("utf-8", "replace"),
                error="" if status == "succeeded" else "process exited with %d" % completed.returncode,
                duration_ms=int((time.monotonic() - started) * 1000),
                artifacts=self._artifacts(root),
            )
