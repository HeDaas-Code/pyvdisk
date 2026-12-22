"""Executor registration and negotiation."""
from __future__ import annotations

import pytest

from pyvdisk.micro import (
    ErrorCode,
    ExecutorDescriptor,
    ExecutorKind,
    ExecutorRegistry,
    MSError,
    parse_program_manifest,
)


def _program(**overrides):
    value = {
        "program_id": "p",
        "format": "wasm",
        "architecture": "wasm32",
        "abi": "ms-abi-1",
        "entry": "/p.wasm",
        "runtime": "wasm32-wasi",
        "runtime_version": "1.0.0",
    }
    value.update(overrides)
    return parse_program_manifest(value)


def _executor(**overrides):
    value = dict(
        executor_id="exec-wasm",
        kind=ExecutorKind.WASM,
        formats=("wasm",),
        architectures=("wasm32",),
        abi_versions=("ms-abi-1",),
        provided_caps=("cpu.compute",),
    )
    value.update(overrides)
    return ExecutorDescriptor(**value)


def test_register_and_duplicate_rejection():
    registry = ExecutorRegistry()
    registry.register(_executor())
    with pytest.raises(MSError) as info:
        registry.register(_executor())
    assert info.value.code is ErrorCode.MS_EEXIST


def test_negotiate_returns_matching_executor():
    registry = ExecutorRegistry().register(_executor())
    result = registry.negotiate(_program(), required_caps=("cpu.compute",))
    assert result.executor.executor_id == "exec-wasm"


def test_priority_then_registration_order():
    registry = ExecutorRegistry()
    registry.register(_executor(executor_id="slow", priority=50))
    registry.register(_executor(executor_id="fast", priority=10))
    assert registry.negotiate(_program()).executor.executor_id == "fast"
    registry2 = ExecutorRegistry()
    registry2.register(_executor(executor_id="first", priority=10))
    registry2.register(_executor(executor_id="second", priority=10))
    assert registry2.negotiate(_program()).executor.executor_id == "first"


def test_unknown_format_is_enosys():
    registry = ExecutorRegistry().register(_executor())
    with pytest.raises(MSError) as info:
        registry.negotiate(_program(format="pe"))
    assert info.value.code is ErrorCode.MS_ENOSYS


def test_architecture_or_abi_mismatch_is_eabi():
    registry = ExecutorRegistry().register(_executor())
    with pytest.raises(MSError) as info:
        registry.negotiate(_program(architecture="x86_64"))
    assert info.value.code is ErrorCode.MS_EABI
    with pytest.raises(MSError) as info:
        registry.negotiate(_program(abi="ms-abi-1"), required_caps=("gpu.compute",))
    assert info.value.code is ErrorCode.MS_ECAPABILITY


def test_host_requirement_mismatch_is_eabi():
    registry = ExecutorRegistry().register(_executor(requires_host=("linux",)))
    with pytest.raises(MSError) as info:
        registry.negotiate(_program())
    assert info.value.code is ErrorCode.MS_EABI
    assert registry.negotiate(_program(), host=("linux",)).executor.executor_id == "exec-wasm"


def test_unregister_unknown_executor():
    registry = ExecutorRegistry()
    with pytest.raises(MSError) as info:
        registry.unregister("missing")
    assert info.value.code is ErrorCode.MS_ENOENT
