"""Guest VFS confinement, mounts and digests."""
from __future__ import annotations

import pytest

from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.vfs import GuestVFS


def test_read_write_inside_mounts(tmp_path):
    vfs = GuestVFS(tmp_path / "root")
    vfs.write_file("/output/result.txt", b"ok")
    assert vfs.read_file("/output/result.txt") == b"ok"
    assert vfs.exists("/output/result.txt")
    assert "result.txt" in vfs.listdir("/output")
    assert vfs.read_file("/output/result.txt") == b"ok"


def test_dotdot_is_rejected(tmp_path):
    vfs = GuestVFS(tmp_path / "root")
    with pytest.raises(MSError) as info:
        vfs.read_file("/input/../../etc/passwd")
    assert info.value.code is ErrorCode.MS_EACCES


def test_unmounted_path_is_not_found(tmp_path):
    vfs = GuestVFS(tmp_path / "root")
    with pytest.raises(MSError) as info:
        vfs.write_file("/etc/passwd", b"nope")
    assert info.value.code is ErrorCode.MS_ENOENT


def test_snapshot_digest_and_manifest(tmp_path):
    vfs = GuestVFS(tmp_path / "root")
    vfs.write_file("/output/a.txt", b"a")
    vfs.write_file("/tmp/b.bin", b"bb")
    snapshot = vfs.snapshot()
    assert snapshot["/output/a.txt"] == b"a"
    assert snapshot["/tmp/b.bin"] == b"bb"
    manifest = {item["path"]: item for item in vfs.manifest()}
    assert manifest["/output/a.txt"]["size"] == 1
    first = vfs.digest()
    vfs.write_file("/output/a.txt", b"changed")
    assert vfs.digest() != first
