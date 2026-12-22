"""WASM executor: stdout, fuel exhaustion and memory limits."""
from __future__ import annotations

import pytest

wasmtime = pytest.importorskip("wasmtime")

from pyvdisk.micro.executors.wasm import WasmExecutor
from pyvdisk.micro.manifest import ProgramManifest
from pyvdisk.micro.protocol import ExecutionLimits, ExecutionRequest


def _manifest():
    return ProgramManifest(
        program_id="wasm-demo",
        format="wasm",
        architecture="wasm32",
        abi="ms-abi-1",
        entry="<request>",
        runtime="wasm32-wasi",
        runtime_version="1.0.0",
    )


HELLO = r'''
(module
  (import "wasi_snapshot_preview1" "fd_write"
    (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 1)
  (data (i32.const 8) "hello\n")
  (func (export "_start")
    (i32.store (i32.const 0) (i32.const 8))
    (i32.store (i32.const 4) (i32.const 6))
    (call $fd_write (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 20))
    drop))
'''

SPIN = r'''
(module
  (func (export "_start")
    (loop $loop (br $loop))))
'''


def test_wasi_stdout():
    result = WasmExecutor().submit(_manifest(), ExecutionRequest(program_id="wasm-demo", source=HELLO))
    assert result.status == "succeeded"
    assert result.exit_code == 0
    assert result.stdout == "hello\n"


def test_fuel_exhaustion_is_a_timeout():
    result = WasmExecutor().submit(
        _manifest(),
        ExecutionRequest(
            program_id="wasm-demo",
            source=SPIN,
            limits=ExecutionLimits(cpu_ms=1),
        ),
    )
    assert result.status == "timed_out"
    assert result.exit_code == 124


def test_memory_limit_is_reported():
    module = r'''(module (memory (export "memory") 2) (func (export "_start")))'''
    result = WasmExecutor().submit(
        _manifest(),
        ExecutionRequest(
            program_id="wasm-demo",
            source=module,
            limits=ExecutionLimits(memory_bytes=4096),
        ),
    )
    assert result.status == "failed"
    assert result.error
