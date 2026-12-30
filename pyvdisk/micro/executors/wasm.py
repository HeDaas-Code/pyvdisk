"""WASM executor backed by the optional ``wasmtime`` dependency."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from ..errors import ErrorCode, MSError
from ..manifest import ProgramManifest
from ..protocol import ExecutionRequest, ExecutionResult
from ..registry import ExecutorDescriptor, ExecutorKind

try:  # optional accelerator-style dependency, like hnswlib
    import wasmtime  # type: ignore
except (ImportError, OSError, RuntimeError):  # absent, missing native library or unsupported CPU
    wasmtime = None


class WasmExecutor:
    """Runs a WASI command module with wasmtime and a disposable guest root."""

    def __init__(self, data_disk=None):
        self.data_disk = data_disk

    def descriptor(self, executor_id="exec-wasm"):
        # type: (str) -> ExecutorDescriptor
        return ExecutorDescriptor(
            executor_id=executor_id,
            kind=ExecutorKind.WASM,
            formats=("wasm",),
            architectures=("wasm32",),
            abi_versions=("ms-abi-1",),
            provided_caps=("cpu.compute", "fs.vdisk"),
            version="0.1",
        )

    def _module_bytes(self, manifest, request):
        if request.source:
            source = request.source
            if isinstance(source, bytes):
                return source
            text = str(source)
            if text.lstrip().startswith("("):
                return wasmtime.wat2wasm(text)
            return text.encode("latin-1")
        if self.data_disk is None:
            raise MSError(ErrorCode.MS_EINVAL, "request has no inline module and no data disk")
        entry = str(manifest.entry or "")
        if not entry.startswith("/"):
            raise MSError(ErrorCode.MS_EINVAL, "guest entry must be absolute", detail={"entry": entry})
        return self.data_disk.fs.read_file(entry)

    def submit(self, manifest, request):
        # type: (ProgramManifest, ExecutionRequest) -> ExecutionResult
        if wasmtime is None:
            raise MSError(ErrorCode.MS_ENOSYS, "wasmtime is unavailable; install pyvdisk[wasm] on a supported platform")
        started = time.monotonic()
        try:
            module_bytes = self._module_bytes(manifest, request)
            config = wasmtime.Config()
            config.consume_fuel = True
            engine = wasmtime.Engine(config)
            store = wasmtime.Store(engine)
            limits = request.limits
            store.set_limits(memory_size=int(limits.memory_bytes or 256 * 1024 * 1024))
            fuel = int(limits.cpu_ms) * 10_000 if limits.cpu_ms else 1_000_000
            store.set_fuel(max(1, fuel))
            with tempfile.TemporaryDirectory(prefix="pyvdisk-wasm-") as root:
                stdout_path = Path(root) / "stdout"
                stderr_path = Path(root) / "stderr"
                stdin_path = Path(root) / "stdin"
                stdin_path.write_bytes(str(request.parameters.get("stdin", "")).encode("utf-8"))
                wasi = wasmtime.WasiConfig()
                wasi.argv = ["guest"] + [str(item) for item in request.argv]
                wasi.env = ["%s=%s" % (key, value) for key, value in dict(request.env or {}).items()]
                wasi.stdin_file = str(stdin_path)
                wasi.stdout_file = str(stdout_path)
                wasi.stderr_file = str(stderr_path)
                store.set_wasi(wasi)
                linker = wasmtime.Linker(engine)
                linker.define_wasi()
                module = wasmtime.Module(engine, module_bytes)
                instance = linker.instantiate(store, module)
                start = instance.exports(store).get("_start")
                if start is None:
                    raise MSError(ErrorCode.MS_EINVAL, "WASM module has no _start export")
                try:
                    start(store)
                except Exception as exc:
                    message = str(exc)
                    status = "timed_out" if "fuel" in message.lower() else "failed"
                    return ExecutionResult(
                        run_id=request.run_id,
                        operation_id=request.operation_id,
                        status=status,
                        exit_code=124 if status == "timed_out" else 1,
                        stdout=stdout_path.read_text(errors="replace") if stdout_path.exists() else "",
                        stderr=stderr_path.read_text(errors="replace") if stderr_path.exists() else "",
                        error=message,
                        duration_ms=int((time.monotonic() - started) * 1000),
                    )
                return ExecutionResult(
                    run_id=request.run_id,
                    operation_id=request.operation_id,
                    status="succeeded",
                    exit_code=0,
                    stdout=stdout_path.read_text(errors="replace") if stdout_path.exists() else "",
                    stderr=stderr_path.read_text(errors="replace") if stderr_path.exists() else "",
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
        except MSError:
            raise
        except Exception as exc:
            return ExecutionResult(
                run_id=request.run_id,
                operation_id=request.operation_id,
                status="failed",
                exit_code=1,
                error=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
