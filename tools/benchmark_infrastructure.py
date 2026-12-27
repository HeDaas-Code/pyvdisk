#!/usr/bin/env python3
"""Small repeatable baseline for the four single-image infrastructure paths.

This is a measurement helper, not a performance gate. It intentionally uses the
public DataDisk, CheckpointStore, DurableQueue, Vector and Log APIs so a future
implementation can compare the same workload without depending on internals.
"""
from __future__ import annotations

import argparse
import json
import platform
import tempfile
import time
from pathlib import Path

from pyvdisk import DataDisk, LogEvent
from pyvdisk.infrastructure import DurableQueue


def _measure(fn):
    started = time.perf_counter()
    result = fn()
    return round((time.perf_counter() - started) * 1000.0, 3), result


def run(items: int, size_mib: int):
    if items <= 0:
        raise ValueError("items must be > 0")
    if size_mib <= 0:
        raise ValueError("size_mib must be > 0")

    with tempfile.TemporaryDirectory(prefix="pyvdisk-bench-") as work:
        image = Path(work) / "bench.vdisk"
        disk = DataDisk.create(image, size_mib * 1024 * 1024).mount()
        try:
            checkpoint_ms, _ = _measure(
                lambda: [disk.checkpoints.set(f"bench-{i}", {"value": i}) for i in range(items)]
            )

            queue = DurableQueue(disk.checkpoints, namespace="bench-queue")

            def queue_work():
                tasks = [queue.enqueue({"value": i}, idempotency_key=f"bench-{i}") for i in range(items)]
                for task in tasks:
                    claimed = queue.claim()
                    if claimed is None:
                        raise RuntimeError("queue claim returned no task")
                    queue.complete(claimed, {"ok": True}, lease_id=claimed.lease_id)

            queue_ms, _ = _measure(queue_work)

            vector_ms, _ = _measure(lambda: _vector_work(disk, items))
            log_ms, _ = _measure(lambda: _log_work(disk, items))
            return {
                "items": items,
                "size_mib": size_mib,
                "python": platform.python_version(),
                "platform": platform.platform(),
                "milliseconds": {
                    "checkpoint_set": checkpoint_ms,
                    "queue_enqueue_claim_complete": queue_ms,
                    "vector_upsert": vector_ms,
                    "log_append": log_ms,
                },
            }
        finally:
            disk.close()


def _vector_work(disk, items):
    disk.vector.create_collection("bench", 3, max_elements=items + 1)
    for i in range(items):
        disk.vector.upsert("bench", str(i), [1.0, float(i % 7), 0.0], {"i": i})


def _log_work(disk, items):
    disk.log.create_stream("bench", segment_events=max(items, 1) + 1)
    for i in range(items):
        disk.log.append("bench", LogEvent(i, "INFO", "benchmark", f"event-{i}", fields={"i": i}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--items", type=int, default=100)
    parser.add_argument("--size-mib", type=int, default=64)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.items, args.size_mib), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
