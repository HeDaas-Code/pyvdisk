"""Compensation failures must keep the WAL readable and block truncation."""
from __future__ import annotations

import pytest

from pyvdisk import DataDisk
from pyvdisk.infrastructure import TransactionParticipant
from pyvdisk.infrastructure import disk as infra_disk
from pyvdisk.infrastructure.disk import DataDiskError


def _new(path):
    return DataDisk.create(path, 32 * 1024 * 1024).mount()


def _boom(*args, **kwargs):
    raise OSError("injected undo failure")


def _kinds(disk):
    return [record.get("kind") for record in disk._wal_records()]


def test_in_process_abort_failure_keeps_wal_and_blocks_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / "abort.vdisk"
    disk = _new(path)
    disk.fs.write_file("/keep.txt", b"original")
    original = infra_disk._apply_undo
    monkeypatch.setattr(infra_disk, "_apply_undo", _boom)

    with pytest.raises(RuntimeError):
        with disk.transaction() as tx:
            tx.set("answer", 42)
            disk.fs.write_file("/keep.txt", b"changed")
            raise RuntimeError("caller failed")

    assert disk._compensation_failures
    assert disk.fs.read_file("/keep.txt") == b"changed"
    assert "compensated" not in _kinds(disk)
    with pytest.raises(DataDiskError):
        disk.checkpoint_wal()
    assert disk.wal_stats()["bytes"] > 0

    monkeypatch.setattr(infra_disk, "_apply_undo", original)
    info = disk.checkpoint_wal()
    assert tx.txid in info["truncated"]["compensated"]
    assert disk.fs.read_file("/keep.txt") == b"original"
    assert disk.get_metadata("answer") is None


def test_mount_recovery_failure_is_reported_and_blocks_truncation(tmp_path, monkeypatch):
    path = tmp_path / "mount.vdisk"
    disk = _new(path)
    tx = disk.transaction()
    tx.__enter__()
    disk.fs.write_file("/fresh.txt", b"data")
    # Simulate process death before commit: release the image without settling.
    disk.vfs.close()

    original = infra_disk._apply_undo
    monkeypatch.setattr(infra_disk, "_apply_undo", _boom)
    reopened = DataDisk(path).mount()
    try:
        report = reopened.recovery_report()
        assert report["compensated"] == []
        assert report["failed"] and report["failed"][0]["txid"] == tx.txid
        assert "compensated" not in _kinds(reopened)
        with pytest.raises(DataDiskError):
            reopened.checkpoint_wal()
        assert reopened.wal_stats()["bytes"] > 0

        monkeypatch.setattr(infra_disk, "_apply_undo", original)
        info = reopened.checkpoint_wal()
        assert tx.txid in info["truncated"]["compensated"]
        assert reopened.fs.exists("/fresh.txt") is False
    finally:
        reopened.close()


class _FailingParticipant(TransactionParticipant):
    def __init__(self, fail=True):
        self.fail = fail

    def abort(self, txid, intents):
        if self.fail:
            raise RuntimeError("participant abort failed")


def test_participant_abort_failure_is_reported_and_blocks_truncation(tmp_path):
    path = tmp_path / "participant.vdisk"
    disk = _new(path)
    tx = disk.transaction()
    tx.__enter__()
    participant = _FailingParticipant()
    tx.enlist(participant, {"op": "write"})
    tx._persist_intents()
    disk.vfs.close()

    reopened = DataDisk(path)
    state = {"fail": True}

    def factory(_disk):
        return _FailingParticipant(fail=state["fail"])

    reopened.register_recovery_participant("_FailingParticipant", factory)
    reopened.mount()
    try:
        report = reopened.recovery_report()
        assert any(item["txid"] == tx.txid for item in report["failed"])
        assert any(
            entry["stage"] == "participant"
            for item in report["failed"]
            for entry in item["errors"]
        )
        with pytest.raises(DataDiskError):
            reopened.checkpoint_wal()

        state["fail"] = False
        info = reopened.checkpoint_wal()
        assert info["truncated"]["failed"] == []
        assert info["remaining_bytes"] == 0
    finally:
        reopened.close()


def test_close_records_checkpoint_failure_without_losing_the_wal(tmp_path, monkeypatch):
    path = tmp_path / "close-failure.vdisk"
    disk = _new(path)
    tx = disk.transaction()
    tx.__enter__()
    disk.fs.write_file("/unfinished.txt", b"data")
    # Simulate a process that lost the transaction owner before shutdown. The
    # WAL remains pending, while close() is allowed to attempt settlement.
    disk.vfs._tx_stack.pop()
    tx._pushed = False
    original = infra_disk._apply_undo
    monkeypatch.setattr(infra_disk, "_apply_undo", _boom)

    # close() deliberately releases the image even when settlement fails. The
    # diagnostic property makes that failure visible to the owner.
    disk.close()

    assert disk.mounted is False
    assert isinstance(disk.last_checkpoint_error, DataDiskError)

    monkeypatch.setattr(infra_disk, "_apply_undo", original)
    reopened = DataDisk(path).mount()
    try:
        assert reopened.fs.exists("/unfinished.txt") is False
    finally:
        reopened.close()
