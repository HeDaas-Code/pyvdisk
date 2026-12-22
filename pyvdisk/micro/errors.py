"""ms-abi-1 error codes and the carrier exception."""
from __future__ import annotations

from enum import IntEnum
from typing import Any, Dict, Optional


class ErrorCode(IntEnum):
    """Stable ms-abi-1 error vocabulary.

    Host errno values never cross the Guest boundary; they are translated into
    one of these codes by the bridge or syscall layer.
    """

    MS_OK = 0
    MS_EINVAL = 1
    MS_ENOENT = 2
    MS_EACCES = 3
    MS_ENOMEM = 4
    MS_EEXIST = 5
    MS_EBUSY = 6
    MS_ETIMEDOUT = 7
    MS_ECANCELLED = 8
    MS_ECAPABILITY = 9
    MS_EABI = 10
    MS_ELINK = 11
    MS_EIO = 12
    MS_ENOSYS = 13


class MSError(Exception):
    """An ms-abi-1 failure: a stable code plus structured detail."""

    def __init__(
        self,
        code,  # type: ErrorCode
        message="",  # type: str
        *,
        detail=None,  # type: Optional[Dict[str, Any]]
    ):
        # type: (...) -> None
        self.code = ErrorCode(code)
        self.detail = dict(detail or {})
        super().__init__(message or self.code.name)

    def as_dict(self):
        # type: () -> Dict[str, Any]
        return {
            "code": self.code.name,
            "value": int(self.code),
            "message": str(self),
            "detail": self.detail,
        }
