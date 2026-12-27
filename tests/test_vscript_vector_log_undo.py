"""VScript transactions compensate vector and log mounts as well as FS mounts."""
from __future__ import annotations

import io

from pyvdisk import LogDisk, LogEvent, VectorDisk
from pyvdisk.vscript import Compiler, MountRegistry, Runtime
from pyvdisk.vscript.runtime import TransactionContext, recover_wal
from pyvdisk.vscript.wal import WriteAheadLog


_VECTOR_PERMISSIONS = {"read", "query", "mutate", "schema"}
_LOG_PERMISSIONS = {"query", "append", "schema", "compact", "retention"}


def _mount_pair(tmp_path):
    vector_path = tmp_path / "vectors.vdisk"
    log_path = tmp_path / "logs.vdisk"
    VectorDisk.create(str(vector_path), 16 * 1024 * 1024)
    LogDisk.create(str(log_path), 16 * 1024 * 1024)
    mounts = MountRegistry()
    vectors = mounts.open("vectors", str(vector_path), permissions=_VECTOR_PERMISSIONS)
    logs = mounts.open("logs", str(log_path), permissions=_LOG_PERMISSIONS)
    return mounts, vectors, logs


def _run(runtime, source, bindings):
    runtime.run(Compiler().compile('language "1.0";\n' + source).ast,
                bindings=bindings)


def test_in_process_rollback_removes_vector_collection_and_log_stream(tmp_path):
    mounts, vectors, logs = _mount_pair(tmp_path)
    try:
        source = """
import std.vector as vector;
import std.log as log;
try {
  transaction {
    vector.create_collection(vectors, "docs", 2);
    vector.upsert(vectors, "docs", "a", [1.0, 0.0]);
    log.create_stream(logs, "events");
    log.emit(logs, "events", "INFO", "test", "transient");
    throw "abort";
  }
} catch(e) { }
"""
        runtime = Runtime(stdout=io.StringIO(), mount_registry=mounts)
        _run(runtime, source, {"vectors": vectors, "logs": logs})

        assert vectors.cap.target.list_collections() == []
        assert logs.cap.target.list_streams() == []
    finally:
        mounts.close()


def test_in_process_rollback_removes_new_log_segments(tmp_path):
    mounts, _vectors, logs = _mount_pair(tmp_path)
    try:
        log = logs.cap.target
        log.create_stream("events", segment_events=1)
        log.append("events", LogEvent(1, "INFO", "test", "baseline"))
        segment_dir = log._dir("events") + "/segments"
        before = sorted(log.vfs.listdir(segment_dir))

        source = """
import std.log as log;
try {
  transaction {
    log.emit(logs, "events", "INFO", "test", "transient");
    throw "abort";
  }
} catch(e) { }
"""
        runtime = Runtime(stdout=io.StringIO(), mount_registry=mounts)
        _run(runtime, source, {"logs": logs})

        assert sorted(log.vfs.listdir(segment_dir)) == before
        assert [event.message for event in log.query("events")] == ["baseline"]
    finally:
        mounts.close()


def test_crash_recovery_restores_vector_and_log_mounts_from_wal(tmp_path):
    mounts, vectors, logs = _mount_pair(tmp_path)
    vector = vectors.cap.target
    log = logs.cap.target
    vector.create_collection("docs", 2)
    vector.upsert("docs", "baseline", [0.0, 1.0], {"v": 0})
    log.create_stream("events")
    log.append("events", LogEvent(1, "INFO", "test", "baseline"))

    wal_path = tmp_path / "vscript.wal"
    wal = WriteAheadLog(wal_path)
    runtime = Runtime(stdout=io.StringIO(), mount_registry=mounts, wal=wal)
    tx = TransactionContext(runtime)
    runtime._transactions.append(tx)
    try:
        _run(runtime, """
import std.vector as vector;
import std.log as log;
vector.upsert(vectors, "docs", "transient", [1.0, 0.0], {"v": 1});
log.emit(logs, "events", "INFO", "test", "transient");
""", {"vectors": vectors, "logs": logs})
    finally:
        runtime._transactions.pop()
        mounts.close()

    original_mounts = MountRegistry()
    vectors2 = original_mounts.open("vectors", str(tmp_path / "vectors.vdisk"), permissions=_VECTOR_PERMISSIONS)
    logs2 = original_mounts.open("logs", str(tmp_path / "logs.vdisk"), permissions=_LOG_PERMISSIONS)
    try:
        report = recover_wal(WriteAheadLog(wal_path), {
            "vectors": vectors2.cap.target,
            "logs": logs2.cap.target,
        })
        assert report["pending"] == [tx.txid]
        assert report["deferred"] == []
        assert vectors2.cap.target.get("docs", "transient") is None
        assert vectors2.cap.target.get("docs", "baseline")["metadata"] == {"v": 0}
        assert [event.message for event in logs2.cap.target.query("events")] == ["baseline"]
    finally:
        original_mounts.close()


def test_crash_recovery_removes_new_log_segments(tmp_path):
    path = tmp_path / "logs.vdisk"
    LogDisk.create(str(path), 16 * 1024 * 1024)
    mounts = MountRegistry()
    logs = mounts.open("logs", str(path), permissions=_LOG_PERMISSIONS)
    log = logs.cap.target
    log.create_stream("events", segment_events=1)
    log.append("events", LogEvent(1, "INFO", "test", "baseline"))
    segment_dir = log._dir("events") + "/segments"
    before = sorted(log.vfs.listdir(segment_dir))
    wal_path = tmp_path / "vscript.wal"
    wal = WriteAheadLog(wal_path)
    runtime = Runtime(stdout=io.StringIO(), mount_registry=mounts, wal=wal)
    tx = TransactionContext(runtime)
    runtime._transactions.append(tx)
    try:
        _run(runtime, """
import std.log as log;
log.emit(logs, "events", "INFO", "test", "transient");
""", {"logs": logs})
    finally:
        runtime._transactions.pop()
        mounts.close()

    reopened_mounts = MountRegistry()
    logs2 = reopened_mounts.open("logs", str(path), permissions=_LOG_PERMISSIONS)
    try:
        report = recover_wal(WriteAheadLog(wal_path), {"logs": logs2.cap.target})
        assert report["pending"] == [tx.txid]
        assert sorted(logs2.cap.target.vfs.listdir(segment_dir)) == before
        assert [event.message for event in logs2.cap.target.query("events")] == ["baseline"]
    finally:
        reopened_mounts.close()
