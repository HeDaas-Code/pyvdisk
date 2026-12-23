"""Executor descriptors and platform negotiation."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple

from .errors import ErrorCode, MSError
from .manifest import ProgramManifest


class ExecutorKind(Enum):
    NATIVE = "NATIVE"
    WASM = "WASM"
    SCRIPT = "SCRIPT"
    EMULATED = "EMULATED"
    WEB = "WEB"


class ExecutorState(Enum):
    REGISTERED = "registered"
    VALIDATING = "validating"
    AVAILABLE = "available"
    DRAINING = "draining"
    UNREGISTERED = "unregistered"
    FAILED = "failed"


@dataclass(frozen=True)
class ExecutorDescriptor:
    executor_id: str
    kind: ExecutorKind
    formats: Tuple[str, ...]
    architectures: Tuple[str, ...]
    abi_versions: Tuple[str, ...]
    runtime_bundle_ref: str = ""
    requires_host: Tuple[str, ...] = ()
    provided_caps: Tuple[str, ...] = ()
    version: str = ""
    content_hash: str = ""
    priority: int = 100
    state: ExecutorState = ExecutorState.AVAILABLE

    def __post_init__(self):
        for name in ("formats", "architectures", "abi_versions", "requires_host", "provided_caps"):
            value = getattr(self, name)
            if not isinstance(value, tuple):
                object.__setattr__(self, name, tuple(value))
        if not self.executor_id:
            raise MSError(ErrorCode.MS_EINVAL, "executor_id is required")
        if not self.formats:
            raise MSError(ErrorCode.MS_EINVAL, "executor needs at least one format", detail={"executor": self.executor_id})


@dataclass(frozen=True)
class Rejection:
    executor_id: str
    reason: str
    detail: Dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Negotiation:
    executor: ExecutorDescriptor
    rejected: Tuple[Rejection, ...] = ()


class ExecutorRegistry:
    """Deterministic executor lookup: lower priority wins, then registration order."""

    def __init__(self):
        self._descriptors = {}  # type: Dict[str, ExecutorDescriptor]
        self._order = {}  # type: Dict[str, int]

    def register(self, descriptor):
        # type: (ExecutorDescriptor) -> "ExecutorRegistry"
        if not isinstance(descriptor, ExecutorDescriptor):
            raise TypeError("descriptor must be an ExecutorDescriptor")
        if descriptor.executor_id in self._descriptors:
            raise MSError(
                ErrorCode.MS_EEXIST,
                "executor already registered",
                detail={"executor_id": descriptor.executor_id},
            )
        self._descriptors[descriptor.executor_id] = descriptor
        self._order[descriptor.executor_id] = len(self._order)
        return self

    def unregister(self, executor_id):
        # type: (str) -> None
        if executor_id not in self._descriptors:
            raise MSError(ErrorCode.MS_ENOENT, "unknown executor", detail={"executor_id": executor_id})
        self._descriptors.pop(executor_id, None)
        self._order.pop(executor_id, None)

    def list(self):
        # type: () -> List[ExecutorDescriptor]
        return [self._descriptors[key] for key in sorted(self._descriptors, key=self._order.get)]

    def negotiate(self, program, *, required_caps=(), host=()):
        # type: (ProgramManifest, Sequence[str], Sequence[str]) -> Negotiation
        if not isinstance(program, ProgramManifest):
            raise TypeError("program must be a ProgramManifest")
        required = set(str(item) for item in required_caps)
        host_set = set(str(item) for item in host)
        rejected = []  # type: List[Rejection]
        candidates = []  # type: List[ExecutorDescriptor]
        format_seen = False
        for descriptor in self.list():
            if descriptor.state is not ExecutorState.AVAILABLE:
                rejected.append(Rejection(descriptor.executor_id, "unavailable", {"state": descriptor.state.value}))
                continue
            if program.format not in descriptor.formats:
                continue
            format_seen = True
            if program.architecture not in descriptor.architectures:
                rejected.append(
                    Rejection(
                        descriptor.executor_id,
                        "architecture",
                        {"required": program.architecture, "available": list(descriptor.architectures)},
                    )
                )
                continue
            if program.abi not in descriptor.abi_versions:
                rejected.append(
                    Rejection(
                        descriptor.executor_id,
                        "abi",
                        {"required": program.abi, "available": list(descriptor.abi_versions)},
                    )
                )
                continue
            missing_host = set(descriptor.requires_host) - host_set
            if missing_host:
                rejected.append(
                    Rejection(descriptor.executor_id, "host", {"missing": sorted(missing_host)})
                )
                continue
            missing_caps = required - set(descriptor.provided_caps)
            if missing_caps:
                rejected.append(
                    Rejection(descriptor.executor_id, "capability", {"missing": sorted(missing_caps)})
                )
                continue
            candidates.append(descriptor)
        if candidates:
            winner = min(candidates, key=lambda item: (item.priority, self._order[item.executor_id]))
            return Negotiation(executor=winner, rejected=tuple(rejected))
        detail = {
            "program_id": program.program_id,
            "format": program.format,
            "architecture": program.architecture,
            "abi": program.abi,
            "rejected": [item.__dict__ for item in rejected],
        }
        if not format_seen:
            raise MSError(ErrorCode.MS_ENOSYS, "no executor supports this format", detail=detail)
        if any(item.reason in ("architecture", "abi", "host") for item in rejected):
            raise MSError(ErrorCode.MS_EABI, "no executor matches architecture/ABI", detail=detail)
        raise MSError(ErrorCode.MS_ECAPABILITY, "no executor provides the required capabilities", detail=detail)
