"""Syscall registry and dispatch skeleton for ms-abi-1."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from .abi import CallEnvelope, Syscall, syscall_name
from .errors import ErrorCode, MSError


@dataclass(frozen=True)
class SyscallResult:
    value: int = 0
    err: int = 0
    aux: int = 0

    @property
    def ok(self):
        # type: () -> bool
        return self.err == 0


Handler = Callable[[CallEnvelope, Any], SyscallResult]


class SyscallDispatcher:
    """Maps a validated envelope to one registered handler.

    The full six-stage pipeline (lift/authorize/convert) arrives with the VFS and
    capability layer; this class is the stable registration point it plugs into.
    """

    def __init__(self):
        self._handlers = {}  # type: Dict[int, Handler]

    def register(self, number, handler):
        # type: (int, Handler) -> "SyscallDispatcher"
        if not callable(handler):
            raise TypeError("handler must be callable")
        self._handlers[int(number)] = handler
        return self

    def handler_for(self, number):
        # type: (int) -> Optional[Handler]
        return self._handlers.get(int(number))

    def dispatch(self, envelope, context=None):
        # type: (CallEnvelope, Any) -> SyscallResult
        envelope.validate()
        handler = self._handlers.get(int(envelope.syscall_nr))
        if handler is None:
            raise MSError(
                ErrorCode.MS_ENOSYS,
                "syscall is not implemented",
                detail={"syscall": syscall_name(int(envelope.syscall_nr))},
            )
        result = handler(envelope, context)
        if not isinstance(result, SyscallResult):
            raise MSError(
                ErrorCode.MS_EIO,
                "syscall handler returned an invalid result",
                detail={"syscall": syscall_name(int(envelope.syscall_nr))},
            )
        return result


def _clock_monotonic(envelope, context):
    return SyscallResult(value=time.monotonic_ns())


def _clock_sleep(envelope, context):
    if envelope.argc != 1:
        raise MSError(ErrorCode.MS_EINVAL, "clock.sleep expects nanoseconds")
    delay = max(0, int(envelope.args[0])) / 1_000_000_000.0
    time.sleep(delay)
    return SyscallResult(value=0)


def default_dispatcher():
    # type: () -> SyscallDispatcher
    dispatcher = SyscallDispatcher()
    dispatcher.register(int(Syscall.CLOCK_MONOTONIC), _clock_monotonic)
    dispatcher.register(int(Syscall.CLOCK_SLEEP), _clock_sleep)
    return dispatcher


class SyscallBroker:
    """Six-stage entry point: decode, lift, authorize, dispatch, convert, audit.

    P3 keeps lift/convert as hooks (handles and buffers arrive with the full
    VFS); the ordering and the audit boundary are already fixed here.
    """

    def __init__(self, dispatcher=None, *, authorize=None, lift=None, audit=None):
        self.dispatcher = dispatcher or default_dispatcher()
        self.authorize = authorize
        self.lift = lift
        self.audit = audit

    def dispatch(self, envelope, context=None):
        # type: (CallEnvelope, Any) -> SyscallResult
        # 1. decode
        envelope.validate()
        # 2. lift (hook): guest handles/paths to system objects
        if self.lift is not None:
            context = self.lift(envelope, context)
        # 3. authorize
        if self.authorize is not None and not self.authorize(envelope, context):
            raise MSError(
                ErrorCode.MS_ECAPABILITY,
                "syscall denied by capability policy",
                detail={"syscall": syscall_name(int(envelope.syscall_nr))},
            )
        # 4. dispatch
        result = self.dispatcher.dispatch(envelope, context)
        # 5. convert + 6. audit
        if self.audit is not None:
            self.audit(envelope, result, context)
        return result
