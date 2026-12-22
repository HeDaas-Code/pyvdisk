"""Runtime, program and provider manifest parsing."""
from __future__ import annotations

import hashlib

import pytest

from pyvdisk.micro import (
    ErrorCode,
    MSError,
    ProviderKind,
    parse_program_manifest,
    parse_provider_manifest,
    parse_runtime_manifest,
    parse_size,
    verify_sha256,
)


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
        "libraries": [
            {"name": "libmsc", "version": "1.0.0", "abi": "ms-abi-1", "source": "guest"},
            {"name": "libcrypto", "version": "3.0", "abi": "ms-abi-1", "source": "host-provider", "provider": "host-crypto"},
        ],
        "limits": {"max_memory": "512MiB", "max_threads": 32, "max_handles": 4096},
    }
    value.update(overrides)
    return value


def _program(**overrides):
    value = {
        "program_id": "example-tool",
        "format": "wasm",
        "architecture": "wasm32",
        "abi": "ms-abi-1",
        "entry": "/programs/example-tool/main.wasm",
        "runtime": "wasm32-wasi",
        "runtime_version": "1.0.0",
        "argv": ["--mode", "batch"],
        "permissions": {"read": ["/input"], "write": ["/output"], "network": False},
        "limits": {"memory": "256MiB", "cpu_seconds": 30, "threads": 4, "open_files": 64},
    }
    value.update(overrides)
    return value


def _provider(**overrides):
    value = {
        "provider_id": "host-crypto",
        "kind": "HOST_LIBRARY",
        "abi": "ms-abi-1",
        "architecture": "x86_64",
        "backend": "libcrypto.so.3",
        "provider_version": "3.0.2",
        "bridge_version": "1.0.0",
        "requires": ["runtime.link.host.host-crypto"],
        "exports": [{"symbol": "ms_sha256", "bridge_id": "sha256", "args": ["buffer:in", "u64:len", "buffer:out"]}],
    }
    value.update(overrides)
    return value


def test_parse_valid_runtime_manifest():
    manifest = parse_runtime_manifest(_runtime())
    assert manifest.runtime_id == "wasm32-wasi"
    assert manifest.limits.max_memory == 512 * 1024 * 1024
    assert manifest.libraries[1].provider == "host-crypto"


def test_parse_valid_program_manifest():
    manifest = parse_program_manifest(_program())
    assert manifest.program_id == "example-tool"
    assert manifest.permissions.read == ("/input",)
    assert manifest.limits.open_files == 64


def test_parse_valid_provider_manifest():
    manifest = parse_provider_manifest(_provider())
    assert manifest.kind is ProviderKind.HOST_LIBRARY
    assert manifest.exports[0].bridge_id == "sha256"


def test_wrong_abi_is_reported():
    with pytest.raises(MSError) as info:
        parse_runtime_manifest(_runtime(abi="ms-abi-2"))
    assert info.value.code is ErrorCode.MS_EABI
    with pytest.raises(MSError) as info:
        parse_program_manifest(_program(abi="nope"))
    assert info.value.code is ErrorCode.MS_EABI


def test_missing_field_is_reported():
    data = _program()
    data.pop("entry")
    with pytest.raises(MSError) as info:
        parse_program_manifest(data)
    assert info.value.code is ErrorCode.MS_EINVAL
    assert info.value.detail["field"] == "entry"


def test_host_provider_library_needs_provider():
    libraries = [{"name": "libz", "version": "1", "abi": "ms-abi-1", "source": "host-provider"}]
    with pytest.raises(MSError) as info:
        parse_runtime_manifest(_runtime(libraries=libraries))
    assert info.value.code is ErrorCode.MS_EINVAL


def test_host_library_provider_needs_bridge_version():
    with pytest.raises(MSError) as info:
        parse_provider_manifest(_provider(bridge_version=""))
    assert info.value.code is ErrorCode.MS_EINVAL


def test_parse_size_units():
    assert parse_size("1B") == 1
    assert parse_size("1KB") == 1000
    assert parse_size("1KiB") == 1024
    assert parse_size("2MiB") == 2 * 1024 * 1024
    with pytest.raises(MSError):
        parse_size("12 parsecs")


def test_verify_sha256_accepts_prefixed_and_bare_digests():
    payload = b"hello"
    digest = hashlib.sha256(payload).hexdigest()
    assert verify_sha256(payload, digest)
    assert verify_sha256(payload, "sha256:" + digest)
    assert not verify_sha256(payload, "0" * 64)
    with pytest.raises(MSError):
        verify_sha256(payload, "not-a-digest")
