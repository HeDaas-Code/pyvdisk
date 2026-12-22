"""ms-abi-1 constants, call envelope and syscall table."""
from __future__ import annotations

import pytest

from pyvdisk.micro import (
    ABI_VERSION,
    MAX_ARGS,
    PAGE_SIZE,
    SYSCALL_BY_NAME,
    CallEnvelope,
    ErrorCode,
    MSError,
    Syscall,
    syscall_name,
    syscall_number,
)


def test_frozen_constants():
    assert ABI_VERSION == 1
    assert PAGE_SIZE == 4096
    assert MAX_ARGS == 8


def test_envelope_accepts_a_well_formed_call():
    envelope = CallEnvelope(abi_version=1, syscall_nr=int(Syscall.FS_OPEN), argc=2, args=(1, 2))
    assert envelope.validate() is envelope


def test_envelope_rejects_wrong_abi():
    with pytest.raises(MSError) as info:
        CallEnvelope(abi_version=2, syscall_nr=1).validate()
    assert info.value.code is ErrorCode.MS_EABI


def test_envelope_rejects_argc_and_args_disagreement():
    with pytest.raises(MSError) as info:
        CallEnvelope(abi_version=1, syscall_nr=1, argc=2, args=(1,)).validate()
    assert info.value.code is ErrorCode.MS_EINVAL


def test_envelope_rejects_too_many_arguments():
    with pytest.raises(MSError) as info:
        CallEnvelope(abi_version=1, syscall_nr=1, argc=9, args=tuple(range(9))).validate()
    assert info.value.code is ErrorCode.MS_EINVAL


def test_envelope_rejects_unknown_flags():
    with pytest.raises(MSError) as info:
        CallEnvelope(abi_version=1, syscall_nr=1, flags=0x80).validate()
    assert info.value.code is ErrorCode.MS_EINVAL


def test_syscall_names_are_unique_and_complete():
    assert len(SYSCALL_BY_NAME) == len(Syscall)
    for member in Syscall:
        assert int(member) in {int(value) for value in SYSCALL_BY_NAME.values()}
        assert syscall_name(int(member)) == syscall_name(int(member))


def test_syscall_lookup_round_trip_and_errors():
    number = syscall_number("fs.read")
    assert number == int(Syscall.FS_READ)
    assert syscall_name(number) == "fs.read"
    with pytest.raises(MSError) as info:
        syscall_number("fs.frobnicate")
    assert info.value.code is ErrorCode.MS_ENOSYS
    with pytest.raises(MSError) as info:
        syscall_name(0x9999)
    assert info.value.code is ErrorCode.MS_ENOSYS
