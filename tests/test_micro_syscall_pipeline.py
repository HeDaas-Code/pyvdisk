"""Syscall broker stages: authorize, dispatch, audit."""
from __future__ import annotations

import pytest

from pyvdisk.micro.abi import CallEnvelope, Syscall
from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.syscall import SyscallBroker, SyscallDispatcher, SyscallResult


def _envelope(number, argc=0, args=()):
    return CallEnvelope(abi_version=1, syscall_nr=int(number), argc=argc, args=args)


def test_authorize_denial_short_circuits_dispatch():
    dispatcher = SyscallDispatcher()
    called = {"n": 0}

    def handler(envelope, context):
        called["n"] += 1
        return SyscallResult(value=1)

    dispatcher.register(int(Syscall.PROCESS_EXIT), handler)
    broker = SyscallBroker(dispatcher, authorize=lambda envelope, context: False)
    with pytest.raises(MSError) as info:
        broker.dispatch(_envelope(Syscall.PROCESS_EXIT))
    assert info.value.code is ErrorCode.MS_ECAPABILITY
    assert called["n"] == 0


def test_lift_and_audit_hooks_run_in_order():
    order = []
    dispatcher = SyscallDispatcher()
    dispatcher.register(int(Syscall.PROCESS_EXIT), lambda envelope, context: SyscallResult(value=9))

    def lift(envelope, context):
        order.append("lift")
        return {"lifted": True}

    def authorize(envelope, context):
        order.append("authorize")
        return True

    def audit(envelope, result, context):
        order.append(("audit", result.value))

    broker = SyscallBroker(dispatcher, authorize=authorize, lift=lift, audit=audit)
    result = broker.dispatch(_envelope(Syscall.PROCESS_EXIT))
    assert result.value == 9
    assert order == ["lift", "authorize", ("audit", 9)]


def test_default_clock_syscall_through_broker():
    broker = SyscallBroker()
    result = broker.dispatch(_envelope(Syscall.CLOCK_MONOTONIC))
    assert result.ok and result.value > 0
