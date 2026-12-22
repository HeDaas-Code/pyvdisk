"""Guest handle encoding and handle-table lifetime."""
from __future__ import annotations

import pytest

from pyvdisk.micro import (
    ErrorCode,
    HandleTable,
    MSError,
    decode_handle,
    encode_handle,
)


def test_encode_decode_round_trip():
    handle = encode_handle(1, 7, 42)
    ref = decode_handle(handle)
    assert (ref.type_tag, ref.generation, ref.slot) == (1, 7, 42)


def test_encode_rejects_out_of_range_fields():
    with pytest.raises(MSError) as info:
        encode_handle(0x100, 1, 1)
    assert info.value.code is ErrorCode.MS_EINVAL
    with pytest.raises(MSError):
        encode_handle(1, -1, 1)
    with pytest.raises(MSError):
        encode_handle(1, 1, -1)


def test_decode_rejects_invalid_values():
    for value in (0, -1, True, "1"):
        with pytest.raises(MSError) as info:
            decode_handle(value)
        assert info.value.code is ErrorCode.MS_EINVAL


def test_allocate_resolve_and_close():
    table = HandleTable()
    handle = table.allocate("file", rights=3)
    entry = table.resolve(handle, expected_type="file")
    assert entry.object_type == "file"
    assert entry.generation >= 1
    table.close(handle)
    with pytest.raises(MSError) as info:
        table.resolve(handle)
    assert info.value.code is ErrorCode.MS_EINVAL


def test_slot_reuse_bumps_generation_and_old_handle_is_stale():
    table = HandleTable()
    first = table.allocate("process")
    first_entry = table.resolve(first)
    table.close(first)
    second = table.allocate("process")
    second_entry = table.resolve(second)
    assert first_entry.slot == second_entry.slot
    assert second_entry.generation == first_entry.generation + 1
    with pytest.raises(MSError):
        table.resolve(first)


def test_type_mismatch_and_unknown_type():
    table = HandleTable()
    handle = table.allocate("memory")
    with pytest.raises(MSError) as info:
        table.resolve(handle, expected_type="file")
    assert info.value.code is ErrorCode.MS_EINVAL
    with pytest.raises(MSError) as info:
        table.allocate("teleporter")
    assert info.value.code is ErrorCode.MS_EINVAL
