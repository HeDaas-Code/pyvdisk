"""Guest handle encoding and the per-process handle table."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from .errors import ErrorCode, MSError

# type tag occupies the top byte, generation the next 32 bits, slot the low 24.
TYPE_TAGS = {
    "file": 1,
    "process": 2,
    "thread": 3,
    "memory": 4,
    "provider": 5,
    "capability": 6,
    "event": 7,
    "device": 8,
}

MAX_SLOT = (1 << 24) - 1
MAX_GENERATION = (1 << 32) - 1


@dataclass(frozen=True)
class HandleRef:
    type_tag: int
    generation: int
    slot: int


def encode_handle(type_tag, generation, slot):
    # type: (int, int, int) -> int
    if not 0 <= int(type_tag) <= 0xFF:
        raise MSError(ErrorCode.MS_EINVAL, "type tag out of range", detail={"type_tag": type_tag})
    if not 0 <= int(generation) <= MAX_GENERATION:
        raise MSError(ErrorCode.MS_EINVAL, "generation out of range", detail={"generation": generation})
    if not 0 <= int(slot) <= MAX_SLOT:
        raise MSError(ErrorCode.MS_EINVAL, "slot out of range", detail={"slot": slot})
    return (int(type_tag) << 56) | (int(generation) << 24) | int(slot)


def decode_handle(value):
    # type: (int) -> HandleRef
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise MSError(ErrorCode.MS_EINVAL, "invalid handle", detail={"handle": value})
    type_tag = (value >> 56) & 0xFF
    generation = (value >> 24) & MAX_GENERATION
    slot = value & MAX_SLOT
    if type_tag == 0:
        raise MSError(ErrorCode.MS_EINVAL, "invalid handle type tag", detail={"handle": value})
    return HandleRef(type_tag=type_tag, generation=generation, slot=slot)


@dataclass
class HandleEntry:
    handle: int
    object_type: str
    type_tag: int
    generation: int
    slot: int
    rights: int = 0
    state: str = "open"


class HandleTable:
    """Handles are opaque to the Guest; this table enforces type and generation."""

    def __init__(self):
        # type: () -> None
        self._entries = {}  # type: Dict[int, HandleEntry]
        self._generation = {}  # type: Dict[int, int]

    def allocate(self, object_type, rights=0):
        # type: (str, int) -> int
        type_tag = TYPE_TAGS.get(object_type)
        if type_tag is None:
            raise MSError(ErrorCode.MS_EINVAL, "unknown object type", detail={"object_type": object_type})
        slot = 0
        while slot in self._entries:
            slot += 1
        if slot > MAX_SLOT:
            raise MSError(ErrorCode.MS_ENOMEM, "handle table exhausted")
        generation = self._generation.get(slot, 0) + 1
        handle = encode_handle(type_tag, generation, slot)
        entry = HandleEntry(
            handle=handle,
            object_type=object_type,
            type_tag=type_tag,
            generation=generation,
            slot=slot,
            rights=int(rights),
        )
        self._entries[slot] = entry
        self._generation[slot] = generation
        return handle

    def resolve(self, handle, expected_type=None):
        # type: (int, Optional[str]) -> HandleEntry
        ref = decode_handle(handle)
        entry = self._entries.get(ref.slot)
        if entry is None or entry.state != "open":
            raise MSError(ErrorCode.MS_EINVAL, "unknown or closed handle", detail={"handle": handle})
        if entry.generation != ref.generation or entry.type_tag != ref.type_tag:
            raise MSError(ErrorCode.MS_EINVAL, "stale or mismatched handle", detail={"handle": handle})
        if expected_type is not None and entry.object_type != expected_type:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "handle type mismatch",
                detail={"expected": expected_type, "actual": entry.object_type},
            )
        return entry

    def close(self, handle):
        # type: (int) -> None
        entry = self.resolve(handle)
        entry.state = "closed"
        self._entries.pop(entry.slot, None)

    def invalidate_all(self):
        # type: () -> None
        for entry in self._entries.values():
            entry.state = "closed"
        self._entries.clear()

    def __len__(self):
        # type: () -> int
        return len(self._entries)
