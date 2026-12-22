"""Frozen pieces of the ms-abi-1 call ABI."""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, IntFlag
from typing import Dict, Tuple

from .errors import ErrorCode, MSError

ABI_VERSION = 1
PAGE_SIZE = 4096
MAX_ARGS = 8


class CallFlags(IntFlag):
    NOWAIT = 1
    CANCELABLE = 2


_KNOWN_FLAGS = int(CallFlags.NOWAIT | CallFlags.CANCELABLE)


@dataclass(frozen=True)
class CallEnvelope:
    """The single shape every Guest-to-system call uses."""

    abi_version: int
    syscall_nr: int
    flags: int = 0
    argc: int = 0
    args: Tuple[int, ...] = ()

    def validate(self):
        # type: () -> "CallEnvelope"
        if self.abi_version != ABI_VERSION:
            raise MSError(
                ErrorCode.MS_EABI,
                "unsupported ABI version",
                detail={"required": ABI_VERSION, "available": self.abi_version},
            )
        if not 0 <= self.argc <= MAX_ARGS:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "argc out of range",
                detail={"argc": self.argc, "max": MAX_ARGS},
            )
        if len(self.args) != self.argc:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "args length does not match argc",
                detail={"argc": self.argc, "length": len(self.args)},
            )
        if self.flags & ~_KNOWN_FLAGS:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "unknown call flags",
                detail={"flags": self.flags, "known": _KNOWN_FLAGS},
            )
        if not isinstance(self.syscall_nr, int) or self.syscall_nr < 0:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "invalid syscall number",
                detail={"syscall_nr": self.syscall_nr},
            )
        return self


class Syscall(IntEnum):
    """Protocol v1 syscall numbers, grouped by object class."""

    # process
    PROCESS_SPAWN = 0x0101
    PROCESS_EXIT = 0x0102
    PROCESS_WAIT = 0x0103
    PROCESS_SIGNAL = 0x0104
    PROCESS_CHECKPOINT = 0x0105

    # thread
    THREAD_CREATE = 0x0201
    THREAD_JOIN = 0x0202
    THREAD_YIELD = 0x0203
    THREAD_CANCEL = 0x0204

    # memory
    MEMORY_MAP = 0x0301
    MEMORY_PROTECT = 0x0302
    MEMORY_UNMAP = 0x0303

    # filesystem
    FS_OPEN = 0x0401
    FS_READ = 0x0402
    FS_WRITE = 0x0403
    FS_SEEK = 0x0404
    FS_STAT = 0x0405
    FS_MKDIR = 0x0406
    FS_REMOVE = 0x0407
    FS_RENAME = 0x0408
    FS_SYNC = 0x0409

    # clock
    CLOCK_MONOTONIC = 0x0501
    CLOCK_SLEEP = 0x0502

    # device
    DEVICE_READ = 0x0601
    DEVICE_WRITE = 0x0602

    # runtime
    BRIDGE_CALL = 0x0701

    # events
    EVENT_CREATE = 0x0801
    EVENT_SET = 0x0802
    EVENT_RESET = 0x0803
    EVENT_WAIT = 0x0804


SYSCALL_BY_NAME = {
    "process.spawn": Syscall.PROCESS_SPAWN,
    "process.exit": Syscall.PROCESS_EXIT,
    "process.wait": Syscall.PROCESS_WAIT,
    "process.signal": Syscall.PROCESS_SIGNAL,
    "process.checkpoint": Syscall.PROCESS_CHECKPOINT,
    "thread.create": Syscall.THREAD_CREATE,
    "thread.join": Syscall.THREAD_JOIN,
    "thread.yield": Syscall.THREAD_YIELD,
    "thread.cancel": Syscall.THREAD_CANCEL,
    "memory.map": Syscall.MEMORY_MAP,
    "memory.protect": Syscall.MEMORY_PROTECT,
    "memory.unmap": Syscall.MEMORY_UNMAP,
    "fs.open": Syscall.FS_OPEN,
    "fs.read": Syscall.FS_READ,
    "fs.write": Syscall.FS_WRITE,
    "fs.seek": Syscall.FS_SEEK,
    "fs.stat": Syscall.FS_STAT,
    "fs.mkdir": Syscall.FS_MKDIR,
    "fs.remove": Syscall.FS_REMOVE,
    "fs.rename": Syscall.FS_RENAME,
    "fs.sync": Syscall.FS_SYNC,
    "clock.monotonic": Syscall.CLOCK_MONOTONIC,
    "clock.sleep": Syscall.CLOCK_SLEEP,
    "device.read": Syscall.DEVICE_READ,
    "device.write": Syscall.DEVICE_WRITE,
    "runtime.bridge_call": Syscall.BRIDGE_CALL,
    "event.create": Syscall.EVENT_CREATE,
    "event.set": Syscall.EVENT_SET,
    "event.reset": Syscall.EVENT_RESET,
    "event.wait": Syscall.EVENT_WAIT,
}

SYSCALL_NAMES = {int(value): name for name, value in SYSCALL_BY_NAME.items()}  # type: Dict[int, str]


def syscall_number(name):
    # type: (str) -> int
    try:
        return int(SYSCALL_BY_NAME[name])
    except KeyError:
        raise MSError(
            ErrorCode.MS_ENOSYS,
            "unknown syscall name",
            detail={"name": name},
        )


def syscall_name(number):
    # type: (int) -> str
    try:
        return SYSCALL_NAMES[int(number)]
    except KeyError:
        raise MSError(
            ErrorCode.MS_ENOSYS,
            "unknown syscall number",
            detail={"number": int(number)},
        )
