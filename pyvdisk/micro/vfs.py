"""Guest VFS namespace: path confinement plus a small mount table."""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

from .errors import ErrorCode, MSError

MOUNTS = {
    "/input": "input",
    "/output": "output",
    "/tmp": "tmp",
}


class GuestVFS:
    """A disposable Guest root backed by one host directory.

    Paths never escape the root: ``..`` is rejected rather than resolved, which
    keeps the confinement rule auditable.
    """

    def __init__(self, root, *, input_files=None):
        self.root = Path(root)
        for name in MOUNTS.values():
            (self.root / name).mkdir(parents=True, exist_ok=True)
        for guest_path, data in (input_files or {}).items():
            self.write_file(guest_path, data)

    def _normalise(self, guest_path):
        raw = str(guest_path).replace("\\", "/")
        if "\x00" in raw:
            raise MSError(ErrorCode.MS_EINVAL, "guest path contains NUL")
        if not raw.startswith("/"):
            raise MSError(ErrorCode.MS_EINVAL, "guest path must be absolute", detail={"path": raw})
        parts = []
        for part in raw.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                raise MSError(ErrorCode.MS_EACCES, "guest path escapes the namespace", detail={"path": raw})
            parts.append(part)
        normalised = "/" + "/".join(parts)
        for mount in MOUNTS:
            if normalised == mount or normalised.startswith(mount + "/"):
                return normalised
        raise MSError(ErrorCode.MS_ENOENT, "path is not under a mounted guest root", detail={"path": raw})

    def host_path(self, guest_path):
        # type: (str) -> Path
        normalised = self._normalise(guest_path)
        for mount, directory in MOUNTS.items():
            if normalised == mount:
                return self.root / directory
            if normalised.startswith(mount + "/"):
                suffix = normalised[len(mount) + 1:]
                return self.root / directory / suffix
        raise MSError(ErrorCode.MS_ENOENT, "unmounted guest path", detail={"path": guest_path})

    def write_file(self, guest_path, data):
        # type: (str, bytes) -> Path
        target = self.host_path(guest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(data))
        return target

    def read_file(self, guest_path):
        # type: (str) -> bytes
        target = self.host_path(guest_path)
        if not target.is_file():
            raise MSError(ErrorCode.MS_ENOENT, "guest file does not exist", detail={"path": guest_path})
        return target.read_bytes()

    def exists(self, guest_path):
        # type: (str) -> bool
        try:
            return self.host_path(guest_path).exists()
        except MSError:
            return False

    def listdir(self, guest_path):
        # type: (str) -> List[str]
        target = self.host_path(guest_path)
        if not target.is_dir():
            raise MSError(ErrorCode.MS_ENOENT, "guest directory does not exist", detail={"path": guest_path})
        return sorted(os.listdir(target))

    def digest(self):
        # type: () -> str
        hasher = hashlib.sha256()
        for guest_path, data in self.snapshot().items():
            hasher.update(guest_path.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(data)
        return hasher.hexdigest()

    def snapshot(self):
        # type: () -> Dict[str, bytes]
        files = {}
        for mount, directory in MOUNTS.items():
            base = self.root / directory
            for path in sorted(base.rglob("*")):
                if path.is_file():
                    relative = path.relative_to(base).as_posix()
                    files[mount + "/" + relative] = path.read_bytes()
        return files

    def manifest(self):
        # type: () -> List[Dict[str, object]]
        return [
            {
                "path": guest_path,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for guest_path, data in self.snapshot().items()
        ]

    def reset(self):
        # type: () -> None
        for directory in MOUNTS.values():
            shutil.rmtree(self.root / directory, ignore_errors=True)
            (self.root / directory).mkdir(parents=True, exist_ok=True)
