"""Dependency closure and executability verdict."""
from __future__ import annotations

from pyvdisk.micro.closure import check_closure
from pyvdisk.micro.manifest import (
    parse_program_manifest,
    parse_provider_manifest,
    parse_runtime_manifest,
)


def _program(**overrides):
    value = {
        "program_id": "demo",
        "format": "wasm",
        "architecture": "wasm32",
        "abi": "ms-abi-1",
        "entry": "/programs/demo/main.wasm",
        "runtime": "wasm32-wasi",
        "runtime_version": "1.0.0",
    }
    value.update(overrides)
    return parse_program_manifest(value)


def _runtime(**overrides):
    value = {
        "runtime_id": "wasm32-wasi",
        "version": "1.0.0",
        "abi": "ms-abi-1",
        "architecture": "wasm32",
        "memory_model": "guest-linear-memory",
        "filesystem_model": "vdisk-capability-fs",
        "hash_algorithm": "sha256",
        "entry": {"init_symbol": "__ms_runtime_init", "gate_symbol": "__ms_gate"},
        "libraries": [],
    }
    value.update(overrides)
    return parse_runtime_manifest(value)


def _provider(**overrides):
    value = {
        "provider_id": "host-crypto",
        "kind": "HOST_LIBRARY",
        "abi": "ms-abi-1",
        "architecture": "x86_64",
        "provider_version": "1",
        "backend": "libcrypto.so.3",
        "bridge_version": "1",
        "requires": ["runtime.link.host.host-crypto"],
        "exports": [],
    }
    value.update(overrides)
    return parse_provider_manifest(value)


def test_complete_closure_is_executable():
    verdict = check_closure(_program(), _runtime())
    assert verdict.executable
    assert verdict.missing == ()
    assert verdict.incompatible == ()


def test_runtime_version_mismatch_is_incompatible():
    verdict = check_closure(_program(runtime_version="2.0.0"), _runtime())
    assert not verdict.executable
    assert verdict.incompatible[0]["kind"] == "runtime-version"


def test_missing_guest_library_is_reported():
    runtime = _runtime(
        libraries=[{"name": "libmsc", "version": "1", "abi": "ms-abi-1", "source": "guest"}]
    )
    verdict = check_closure(_program(), runtime, library_exists=lambda name: False)
    assert not verdict.executable
    assert verdict.missing[0]["kind"] == "library"


def test_missing_host_provider_is_reported():
    runtime = _runtime(
        libraries=[{"name": "libcrypto", "version": "3", "abi": "ms-abi-1",
                    "source": "host-provider", "provider": "host-crypto"}]
    )
    verdict = check_closure(_program(), runtime, providers=())
    assert not verdict.executable
    assert verdict.missing[0]["kind"] == "provider"


def test_denied_provider_capability_is_reported():
    verdict = check_closure(_program(), _runtime(), providers=(_provider(),), granted=())
    assert not verdict.executable
    assert "runtime.link.host.host-crypto" in verdict.denied_capabilities
