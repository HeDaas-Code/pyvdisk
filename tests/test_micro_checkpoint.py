"""Minimal checkpoint image persistence and verification."""
from __future__ import annotations

import pytest

from pyvdisk.micro.checkpoint import CheckpointImage, MicroCheckpointStore, digest_bytes
from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.vfs import GuestVFS


def test_save_load_round_trip(tmp_path):
    store = MicroCheckpointStore(tmp_path / "cp")
    memory = b"guest memory"
    image = CheckpointImage(
        run_id="run-1",
        executor_id="exec-wasm",
        memory_digest=digest_bytes(memory),
        link_table={"libmsc": "guest"},
    )
    path = store.save(image)
    assert path.exists()
    loaded = store.load(image.checkpoint_id)
    assert loaded.run_id == "run-1"
    assert loaded.memory_digest == digest_bytes(memory)
    assert loaded.link_table == {"libmsc": "guest"}


def test_verify_detects_tampering(tmp_path):
    store = MicroCheckpointStore(tmp_path / "cp")
    vfs = GuestVFS(tmp_path / "root")
    vfs.write_file("/output/a.txt", b"a")
    image = CheckpointImage(
        run_id="run-2",
        memory_digest=digest_bytes(b"memory"),
        vfs_digest=vfs.digest(),
    )
    store.save(image)
    assert store.verify(image.checkpoint_id, memory=b"memory", vfs=vfs)
    assert not store.verify(image.checkpoint_id, memory=b"tampered")
    vfs.write_file("/output/a.txt", b"changed")
    assert not store.verify(image.checkpoint_id, vfs=vfs)


def test_missing_checkpoint_is_reported(tmp_path):
    store = MicroCheckpointStore(tmp_path / "cp")
    with pytest.raises(MSError) as info:
        store.load("missing")
    assert info.value.code is ErrorCode.MS_ENOENT
