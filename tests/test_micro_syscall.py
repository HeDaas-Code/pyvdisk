"""Syscall dispatcher registration and error behaviour."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from pyvdisk.micro.abi import CallEnvelope, Syscall
from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.syscall import SyscallDispatcher, SyscallResult, default_dispatcher


def test_default_clock_syscalls():
    dispatcher = default_dispatcher()
    stamp = dispatcher.dispatch(CallEnvelope(abi_version=1, syscall_nr=int(Syscall.CLOCK_MONOTONIC)))
    assert stamp.ok and stamp.value > 0
    with patch("pyvdisk.micro.syscall.time.sleep") as sleep:
        slept = dispatcher.dispatch(
            CallEnvelope(abi_version=1, syscall_nr=int(Syscall.CLOCK_SLEEP), argc=1, args=(1_000_000,))
        )
    assert slept.ok and slept.value == 0
    sleep.assert_called_once_with(0.001)


def test_unknown_syscall_is_enosys():
    with pytest.raises(MSError) as info:
        SyscallDispatcher().dispatch(
            CallEnvelope(abi_version=1, syscall_nr=int(Syscall.FS_OPEN))
        )
    assert info.value.code is ErrorCode.MS_ENOSYS


def test_custom_handler_receives_envelope():
    seen = {}
    dispatcher = SyscallDispatcher()

    def handler(envelope, context):
        seen["argc"] = envelope.argc
        return SyscallResult(value=7, aux=1)

    dispatcher.register(int(Syscall.PROCESS_EXIT), handler)
    result = dispatcher.dispatch(
        CallEnvelope(abi_version=1, syscall_nr=int(Syscall.PROCESS_EXIT), argc=1, args=(7,)),
        context={"pid": 1},
    )
    assert result.value == 7 and result.aux == 1
    assert seen["argc"] == 1


def test_invalid_handler_result_is_eio():
    dispatcher = SyscallDispatcher()
    dispatcher.register(int(Syscall.PROCESS_EXIT), lambda envelope, context: 1)
    with pytest.raises(MSError) as info:
        dispatcher.dispatch(CallEnvelope(abi_version=1, syscall_nr=int(Syscall.PROCESS_EXIT)))
    assert info.value.code is ErrorCode.MS_EIO
