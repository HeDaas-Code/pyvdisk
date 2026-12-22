"""Protocol objects carried by ms-abi-1.

These are plain data records plus the small invariants the protocol depends on.
They deliberately hold no host resources: no file descriptors, pointers,
threads or library addresses.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum, IntFlag
from typing import Dict, Optional

from .errors import ErrorCode, MSError


class Rights(IntFlag):
    READ = 1
    WRITE = 2
    APPEND = 4
    EXECUTE = 8
    MAP = 16
    STAT = 32
    WAIT = 64
    SIGNAL = 128
    CONTROL = 256
    DUPLICATE = 512
    TRANSFER = 1024


class MemoryProtection(IntFlag):
    READ = 1
    WRITE = 2
    EXEC = 4


def validate_protection(protection):
    # type: (int) -> int
    value = int(protection)
    if value & int(MemoryProtection.EXEC) and value & int(MemoryProtection.WRITE):
        raise MSError(
            ErrorCode.MS_EACCES,
            "writable-executable pages require an explicit runtime profile",
            detail={"protection": value},
        )
    return value


class ProcessState(Enum):
    CREATED = "created"
    INITIALIZING = "initializing"
    READY = "ready"
    RUNNING = "running"
    BLOCKED = "blocked"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"
    REVOKED = "revoked"


class ThreadState(Enum):
    CREATED = "created"
    READY = "ready"
    RUNNING = "running"
    BLOCKED = "blocked"
    SUSPENDED = "suspended"
    CANCEL_REQUESTED = "cancel_requested"
    EXITING = "exiting"
    CLOSED = "closed"


class MemoryState(Enum):
    UNMAPPED = "unmapped"
    RESERVED = "reserved"
    COMMITTED = "committed"
    RESIDENT = "resident"
    SPILLED = "spilled"
    CHECKPOINTED = "checkpointed"
    DIRTY = "dirty"


class MemoryBacking(Enum):
    ANONYMOUS = "anonymous"
    VDISK_FILE = "vdisk-file"
    PROGRAM_IMAGE = "program-image"
    RUNTIME_IMAGE = "runtime-image"
    SHARED_MEMORY = "shared-memory"
    CHECKPOINT_IMAGE = "checkpoint-image"


class FileType(Enum):
    REGULAR = "regular"
    DIRECTORY = "directory"
    SYMLINK = "symlink"
    PIPE = "pipe"
    DEVICE = "device"
    SOCKET_ENDPOINT = "socket-endpoint"
    VIRTUAL = "virtual"


class ProviderKind(Enum):
    GUEST_NATIVE = "GUEST_NATIVE"
    HOST_LIBRARY = "HOST_LIBRARY"
    VDISK_SERVICE = "VDISK_SERVICE"
    VIRTUAL_DEVICE = "VIRTUAL_DEVICE"
    EMULATED_DEVICE = "EMULATED_DEVICE"
    REMOTE_SERVICE = "REMOTE_SERVICE"


class ProviderState(Enum):
    REGISTERED = "registered"
    VALIDATING = "validating"
    AVAILABLE = "available"
    BOUND = "bound"
    DRAINING = "draining"
    UNLOADED = "unloaded"
    FAILED = "failed"


class CapabilityState(Enum):
    ISSUED = "issued"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"
    EXPIRED = "expired"
    CONSUMED = "consumed"


def _resource_within(child, parent):
    # type: (str, str) -> bool
    if parent in ("*", ""):
        return True
    if child == parent:
        return True
    return child.startswith(parent.rstrip("/") + "/")


@dataclass
class Capability:
    """A revocable grant over one resource and a set of operations."""

    resource: str
    operations: Rights
    subject_id: str = ""
    capability_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: CapabilityState = CapabilityState.ISSUED
    expires_at_ns: Optional[int] = None
    quota: Optional[int] = None

    def attenuate(
        self,
        *,
        operations,  # type: Rights
        resource=None,  # type: Optional[str]
        expires_at_ns=None,  # type: Optional[int]
        quota=None,  # type: Optional[int]
    ):
        # type: (...) -> "Capability"
        requested = Rights(int(operations))
        if int(requested) & ~int(self.operations):
            raise MSError(
                ErrorCode.MS_ECAPABILITY,
                "capability cannot gain operations",
                detail={"parent": int(self.operations), "requested": int(requested)},
            )
        child_resource = self.resource if resource is None else str(resource)
        if not _resource_within(child_resource, self.resource):
            raise MSError(
                ErrorCode.MS_ECAPABILITY,
                "capability resource outside parent scope",
                detail={"parent": self.resource, "requested": child_resource},
            )
        child_expiry = self.expires_at_ns if expires_at_ns is None else int(expires_at_ns)
        if self.expires_at_ns is not None and child_expiry is not None and child_expiry > self.expires_at_ns:
            raise MSError(
                ErrorCode.MS_ECAPABILITY,
                "capability expiry cannot outlive parent",
                detail={"parent": self.expires_at_ns, "requested": child_expiry},
            )
        child_quota = self.quota if quota is None else int(quota)
        if self.quota is not None and child_quota is not None and child_quota > self.quota:
            raise MSError(
                ErrorCode.MS_ECAPABILITY,
                "capability quota cannot exceed parent",
                detail={"parent": self.quota, "requested": child_quota},
            )
        return Capability(
            resource=child_resource,
            operations=requested,
            subject_id=self.subject_id,
            state=CapabilityState.ISSUED,
            expires_at_ns=child_expiry,
            quota=child_quota,
        )

    def active(self, now_ns=None):
        # type: (Optional[int]) -> bool
        if self.state not in (CapabilityState.ISSUED, CapabilityState.ACTIVE):
            return False
        now = time.time_ns() if now_ns is None else int(now_ns)
        return self.expires_at_ns is None or now < self.expires_at_ns

    def covers(self, resource, operation):
        # type: (str, Rights) -> bool
        return _resource_within(str(resource), self.resource) and bool(
            int(operation) & int(self.operations)
        )


@dataclass
class ProcessRecord:
    process_id: str
    program_id: str
    runtime_id: str
    state: ProcessState = ProcessState.CREATED
    cwd: str = "/"
    argv: tuple = ()
    env: Dict[str, str] = field(default_factory=dict)
    memory_limit: int = 0
    thread_limit: int = 0
    exit_code: Optional[int] = None
    created_at_ns: int = field(default_factory=time.time_ns)


@dataclass
class ThreadRecord:
    thread_id: str
    process_id: str
    state: ThreadState = ThreadState.CREATED
    entry_point: int = 0
    stack_region: str = ""
    tls_region: Optional[str] = None
    created_at_ns: int = field(default_factory=time.time_ns)


@dataclass
class MemoryRegionRecord:
    region_id: str
    process_id: str
    base: int
    size: int
    protection: int = int(MemoryProtection.READ)
    backing: MemoryBacking = MemoryBacking.ANONYMOUS
    state: MemoryState = MemoryState.RESERVED
    file_ref: Optional[str] = None
    file_offset: Optional[int] = None
    snapshot_policy: str = "volatile"
    dirty_bytes: int = 0

    def __post_init__(self):
        if self.base % 4096 or self.size % 4096:
            raise MSError(
                ErrorCode.MS_EINVAL,
                "memory region must be page aligned",
                detail={"base": self.base, "size": self.size, "page": 4096},
            )
        self.protection = validate_protection(self.protection)


@dataclass
class FileNode:
    node_id: str
    guest_path: str
    file_type: FileType = FileType.REGULAR
    size: int = 0
    mode: int = 0o644
    content_generation: int = 0
    metadata_generation: int = 0
    persistent: bool = True


@dataclass
class FileHandle:
    node_id: str
    open_flags: int = 0
    rights: Rights = Rights.READ
    offset: int = 0
    append_mode: bool = False
    close_on_exec: bool = False
    state: str = "open"


@dataclass
class ProviderRecord:
    provider_id: str
    provider_kind: ProviderKind
    abi_version: str
    architecture: str
    implementation_version: str = ""
    state: ProviderState = ProviderState.REGISTERED
    exported_symbols: tuple = ()
    imported_capabilities: tuple = ()
    compatibility_hash: str = ""
