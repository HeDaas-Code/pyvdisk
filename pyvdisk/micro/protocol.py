"""Execution request/result values shared by the service and executors."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class ExecutionLimits:
    memory_bytes: int = 0
    cpu_ms: int = 0
    wall_ms: int = 60_000
    threads: int = 1
    open_files: int = 64
    output_bytes: int = 8 * 1024 * 1024

    def as_dict(self):
        # type: () -> Dict[str, int]
        return asdict(self)


@dataclass(frozen=True)
class ExecutionRequest:
    program_id: str
    format: str = "vscript"
    operation_id: str = ""
    run_id: str = ""
    source: str = ""
    argv: Tuple[str, ...] = ()
    parameters: Dict[str, Any] = field(default_factory=dict)
    env: Dict[str, str] = field(default_factory=dict)
    cwd: str = "/"
    limits: ExecutionLimits = field(default_factory=ExecutionLimits)
    capabilities: Tuple[Any, ...] = ()
    resume_from: str = ""

    def __post_init__(self):
        if not str(self.program_id or "").strip():
            from .errors import ErrorCode, MSError

            raise MSError(ErrorCode.MS_EINVAL, "program_id is required")


@dataclass(frozen=True)
class ExecutionResult:
    run_id: str
    operation_id: str
    status: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    error: str = ""
    duration_ms: int = 0
    value: Any = None
    artifacts: Tuple[Dict[str, Any], ...] = ()

    def as_dict(self):
        # type: () -> Dict[str, Any]
        payload = asdict(self)
        if payload.get("value") is not None:
            payload["value"] = repr(payload["value"])
        return payload
