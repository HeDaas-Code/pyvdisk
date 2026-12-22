"""Capability attenuation and protocol object invariants."""
from __future__ import annotations

import time

import pytest

from pyvdisk.micro import (
    Capability,
    ErrorCode,
    MSError,
    MemoryProtection,
    MemoryRegionRecord,
    Rights,
    validate_protection,
)


def _capability(**overrides):
    values = dict(resource="/output", operations=Rights.READ | Rights.WRITE)
    values.update(overrides)
    return Capability(**values)


def test_attenuation_can_only_narrow():
    parent = _capability()
    child = parent.attenuate(operations=Rights.READ, resource="/output/reports")
    assert child.operations == Rights.READ
    assert child.resource == "/output/reports"
    assert child.capability_id != parent.capability_id


def test_attenuation_rejects_new_operations():
    with pytest.raises(MSError) as info:
        _capability().attenuate(operations=Rights.READ | Rights.EXECUTE)
    assert info.value.code is ErrorCode.MS_ECAPABILITY


def test_attenuation_rejects_resource_escape():
    with pytest.raises(MSError) as info:
        _capability(resource="/output").attenuate(operations=Rights.READ, resource="/etc")
    assert info.value.code is ErrorCode.MS_ECAPABILITY


def test_attenuation_rejects_longer_expiry_and_bigger_quota():
    parent = _capability(expires_at_ns=1000, quota=10)
    with pytest.raises(MSError):
        parent.attenuate(operations=Rights.READ, expires_at_ns=2000)
    with pytest.raises(MSError):
        parent.attenuate(operations=Rights.READ, quota=20)


def test_active_honours_expiry():
    now = time.time_ns()
    assert _capability(expires_at_ns=now + 10_000).active(now)
    assert not _capability(expires_at_ns=now - 1).active(now)


def test_covers_checks_resource_and_operation():
    capability = _capability(resource="/output")
    assert capability.covers("/output/a.txt", Rights.READ)
    assert not capability.covers("/etc/passwd", Rights.READ)
    assert not capability.covers("/output/a.txt", Rights.EXECUTE)


def test_writable_executable_protection_is_rejected():
    with pytest.raises(MSError) as info:
        validate_protection(MemoryProtection.READ | MemoryProtection.WRITE | MemoryProtection.EXEC)
    assert info.value.code is ErrorCode.MS_EACCES
    assert validate_protection(MemoryProtection.READ | MemoryProtection.WRITE) == 3


def test_memory_region_requires_page_alignment():
    with pytest.raises(MSError):
        MemoryRegionRecord(region_id="r", process_id="p", base=1, size=4096)
    with pytest.raises(MSError):
        MemoryRegionRecord(region_id="r", process_id="p", base=0, size=1000)
    record = MemoryRegionRecord(region_id="r", process_id="p", base=4096, size=8192)
    assert record.base == 4096
