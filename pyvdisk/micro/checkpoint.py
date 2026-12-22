"""Minimal checkpoint image for result-resume workflows (P3)."""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .errors import ErrorCode, MSError


@dataclass
class CheckpointImage:
    run_id: str
    executor_id: str = ""
    memory_digest: str = ""
    vfs_digest: str = ""
    link_table: Dict[str, Any] = field(default_factory=dict)
    created_at_ns: int = field(default_factory=time.time_ns)
    checkpoint_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_dict(self):
        # type: () -> Dict[str, Any]
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        # type: (Dict[str, Any]) -> "CheckpointImage"
        return cls(**{key: value[key] for key in (
            "run_id", "executor_id", "memory_digest", "vfs_digest",
            "link_table", "created_at_ns", "checkpoint_id") if key in value})


def digest_bytes(payload):
    # type: (bytes) -> str
    return hashlib.sha256(bytes(payload)).hexdigest()


class MicroCheckpointStore:
    """JSON checkpoints on the host; no guest pointers are ever stored."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, checkpoint_id):
        return self.root / ("%s.json" % checkpoint_id)

    def save(self, image):
        # type: (CheckpointImage) -> Path
        target = self._path(image.checkpoint_id)
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(image.to_dict(), ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(temp, target)
        return target

    def load(self, checkpoint_id):
        # type: (str) -> CheckpointImage
        target = self._path(checkpoint_id)
        if not target.is_file():
            raise MSError(ErrorCode.MS_ENOENT, "checkpoint does not exist", detail={"checkpoint_id": checkpoint_id})
        return CheckpointImage.from_dict(json.loads(target.read_text(encoding="utf-8")))

    def verify(self, checkpoint_id, *, memory=None, vfs=None):
        # type: (str, Optional[bytes], Any) -> bool
        image = self.load(checkpoint_id)
        if memory is not None and digest_bytes(memory) != image.memory_digest:
            return False
        if vfs is not None and hasattr(vfs, "digest") and vfs.digest() != image.vfs_digest:
            return False
        return True
