"""Tests for pyvdisk.agent_backends (stdlib unittest, no third-party deps).

Run:  .venv/bin/python -m pytest -q tests/test_agent_backends.py
  or: python -m unittest tests.test_agent_backends -v
"""
from __future__ import annotations

import os
import tempfile
import unittest

from pyvdisk.agent_backends import (
    KEY_PREFIXES,
    BackendDoctor,
    BackendError,
    CheckpointBackend,
    InMemoryBackend,
    ScopedBackend,
    open_data_disk_backend,
)

IMAGE_BYTES = 8 * 1024 * 1024


class FakeStore:
    """CheckpointStore-shaped store with get/set only (no keys())."""

    def __init__(self, data=None):
        self.data = dict(data or {})
        self.calls = []

    def get(self, key, default=None):
        self.calls.append(("get", key))
        return self.data.get(key, default)

    def set(self, key, value):
        self.calls.append(("set", key))
        self.data[key] = value

    # deliberately no keys()


class StoreWithKeys(FakeStore):
    def keys(self):
        return list(reversed(sorted(self.data)))


class BareStore:
    """get/set only: no keys() and no ``data`` mapping to fall back on."""

    def __init__(self):
        self._d = {}

    def get(self, key, default=None):
        return self._d.get(key, default)

    def set(self, key, value):
        self._d[key] = value


class GetOnlyBackend:
    """Broken backend: has get, no set, no keys."""

    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)


class NoKeysBackend:
    """Usable backend that cannot enumerate keys (no keys() at all)."""

    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class WrongKeysBackend(InMemoryBackend):
    """Backend whose keys() returns a non-list."""

    def keys(self):
        return iter(sorted(super().keys()))


class InMemoryBackendTests(unittest.TestCase):
    def test_set_get_roundtrip(self):
        backend = InMemoryBackend()
        self.assertIsNone(backend.get("missing"))
        self.assertEqual(backend.get("missing", "fallback"), "fallback")
        backend.set("alpha", {"v": 1})
        self.assertEqual(backend.get("alpha"), {"v": 1})

    def test_initial_values_load(self):
        backend = InMemoryBackend({"a": 1, "b": {"c": 2}})
        self.assertEqual(backend.keys(), ["a", "b"])
        self.assertEqual(backend.get("b"), {"c": 2})

    def test_keys_sorted_and_len(self):
        backend = InMemoryBackend()
        backend.set("z", 1)
        backend.set("a", 2)
        backend.set("m", 3)
        self.assertEqual(backend.keys(), ["a", "m", "z"])
        self.assertEqual(len(backend), 3)

    def test_snapshot_restore_roundtrip(self):
        backend = InMemoryBackend({"keep": {"n": 1}})
        snap = backend.snapshot()
        backend.set("extra", 2)
        self.assertEqual(backend.keys(), ["extra", "keep"])
        backend.restore(snap)
        self.assertEqual(backend.keys(), ["keep"])
        self.assertEqual(backend.get("keep"), {"n": 1})

    def test_snapshot_is_detached(self):
        backend = InMemoryBackend({"doc": {"n": 1}})
        snap = backend.snapshot()
        snap["doc"]["n"] = 99
        snap["injected"] = True
        self.assertEqual(backend.get("doc"), {"n": 1})
        self.assertEqual(backend.keys(), ["doc"])

    def test_read_values_are_detached(self):
        backend = InMemoryBackend({"doc": {"n": 1}})
        live = backend.get("doc")
        live["n"] = 42
        self.assertEqual(backend.get("doc"), {"n": 1})

    def test_instances_are_isolated(self):
        first = InMemoryBackend({"shared": 1})
        second = InMemoryBackend({"shared": 1})
        first.set("only-first", True)
        self.assertEqual(second.keys(), ["shared"])
        self.assertNotIn("only-first", second.keys())
        self.assertIsNot(first.snapshot(), second.snapshot())


class ScopedBackendTests(unittest.TestCase):
    def test_same_key_in_two_scopes_does_not_collide(self):
        root = InMemoryBackend()
        one = ScopedBackend(root, "agent.one")
        two = ScopedBackend(root, "agent.two")
        one.set("state", {"who": "one"})
        two.set("state", {"who": "two"})
        self.assertEqual(one.get("state"), {"who": "one"})
        self.assertEqual(two.get("state"), {"who": "two"})
        # physical keys are distinct, and untouched by the other scope
        self.assertIn("agent.one/state", root.keys())
        self.assertIn("agent.two/state", root.keys())

    def test_keys_strips_prefix_and_ignores_other_scopes(self):
        root = InMemoryBackend()
        root.set("unscoped", 0)
        # shares the prefix text but not the separator boundary -> not ours
        root.set("agent.oneX/state", 0)
        scope = ScopedBackend(root, "agent.one")
        scope.set("alpha", 1)
        scope.set("beta", 2)
        self.assertEqual(scope.keys(), ["alpha", "beta"])
        self.assertEqual(scope.get("unscoped", "absent"), "absent")
        self.assertEqual(scope.get("agent.oneX/state", "absent"), "absent")

    def test_missing_key_returns_default(self):
        scope = ScopedBackend(InMemoryBackend(), "s")
        self.assertEqual(scope.get("nope", 7), 7)
        self.assertIsNone(scope.get("nope"))

    def test_invalid_prefix_raises(self):
        root = InMemoryBackend()
        for bad in ("", "has space", "tab\there", "new\nline", "a/b", None, 7):
            with self.assertRaises(BackendError):
                ScopedBackend(root, bad)

    def test_none_backend_raises(self):
        with self.assertRaises(BackendError):
            ScopedBackend(None, "ok")

    def test_keys_degrades_when_backend_cannot_enumerate(self):
        scope = ScopedBackend(NoKeysBackend(), "s")
        scope.set("k", 1)
        self.assertEqual(scope.keys(), [])


class CheckpointBackendTests(unittest.TestCase):
    def test_read_write_through_store(self):
        store = FakeStore()
        backend = CheckpointBackend(store)
        backend.set("__core_tasks__", {"items": {"t1": {"status": "done"}}})
        self.assertEqual(store.data["__core_tasks__"],
                         {"items": {"t1": {"status": "done"}}})
        self.assertEqual(backend.get("__core_tasks__")["items"]["t1"]["status"], "done")
        self.assertEqual(backend.get("absent", "d"), "d")

    def test_store_property(self):
        store = FakeStore()
        self.assertIs(CheckpointBackend(store).store, store)

    def test_keys_falls_back_to_data_mapping(self):
        store = FakeStore({"a": 1})
        backend = CheckpointBackend(store)
        # CheckpointStore itself looks like this: no keys(), a .data dict
        self.assertEqual(backend.keys(), ["a"])
        # reads and writes keep working
        backend.set("b", 2)
        self.assertEqual(store.data["b"], 2)
        self.assertEqual(backend.keys(), ["a", "b"])

    def test_keys_degrades_to_empty_without_keys_or_data(self):
        backend = CheckpointBackend(BareStore())
        self.assertEqual(backend.keys(), [])
        backend.set("b", 2)
        self.assertEqual(backend.get("b"), 2)
        self.assertEqual(backend.keys(), [])

    def test_keys_uses_store_keys_when_present(self):
        store = StoreWithKeys({"z": 1, "a": 2})
        self.assertEqual(CheckpointBackend(store).keys(), ["a", "z"])

    def test_keys_uses_data_mapping_when_no_keys_method(self):
        store = FakeStore({"k": 1})
        store.keys = None  # attribute exists but is not callable
        self.assertEqual(CheckpointBackend(store).keys(), ["k"])

    def test_invalid_store_raises(self):
        with self.assertRaises(BackendError):
            CheckpointBackend(None)

    def test_blank_key_raises(self):
        backend = CheckpointBackend(FakeStore())
        with self.assertRaises(BackendError):
            backend.get("")
        with self.assertRaises(BackendError):
            backend.set("   ", 1)


class OpenDataDiskBackendTests(unittest.TestCase):
    def test_missing_image_without_create_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "absent.vdisk")
            with self.assertRaises(BackendError):
                open_data_disk_backend(path, create_if_missing=False)
            self.assertFalse(os.path.exists(path))

    def test_create_if_missing_needs_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sizeless.vdisk")
            with self.assertRaises(BackendError):
                open_data_disk_backend(path, create_if_missing=True)
            self.assertFalse(os.path.exists(path))

    def test_create_then_read_write_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "agent.vdisk")
            backend, disk = open_data_disk_backend(
                path, size_bytes=IMAGE_BYTES, create_if_missing=True)
            try:
                self.assertTrue(os.path.exists(path))
                self.assertTrue(disk.mounted)
                self.assertIsInstance(backend, CheckpointBackend)
                backend.set("__core_identity__", {"agent_id": "a1", "version": 1})
                self.assertEqual(backend.get("__core_identity__")["agent_id"], "a1")
            finally:
                disk.close()

            backend2, disk2 = open_data_disk_backend(path)
            try:
                self.assertEqual(
                    backend2.get("__core_identity__")["agent_id"], "a1")
            finally:
                disk2.close()

    def test_existing_image_opens_without_create_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "existing.vdisk")
            backend, disk = open_data_disk_backend(
                path, size_bytes=IMAGE_BYTES, create_if_missing=True)
            backend.set("k", {"v": 1})
            disk.close()
            backend2, disk2 = open_data_disk_backend(path)
            try:
                self.assertEqual(backend2.get("k"), {"v": 1})
            finally:
                disk2.close()

    def test_bad_size_bytes_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.vdisk")
            for bad in (0, -1, "1024", True):
                with self.assertRaises(BackendError):
                    open_data_disk_backend(path, size_bytes=bad,
                                           create_if_missing=True)


class BackendDoctorTests(unittest.TestCase):
    def test_healthy_backend_reports_ok(self):
        backend = InMemoryBackend({
            "__core_identity__": {"agent_id": "a1"},
            "__core_tasks__": {"items": {}},
            "unrelated": 1,
        })
        report = BackendDoctor(backend).report()
        self.assertTrue(report["ok"])
        self.assertEqual(report["problems"], [])
        self.assertIn("unrelated", report["keys"])
        self.assertEqual(report["reserved_keys"],
                         ["__core_identity__", "__core_tasks__"])

    def test_empty_backend_is_ok(self):
        report = BackendDoctor(InMemoryBackend()).report()
        self.assertTrue(report["ok"])
        self.assertEqual(report["keys"], [])
        self.assertEqual(report["reserved_keys"], [])

    def test_backend_without_set_fails(self):
        report = BackendDoctor(GetOnlyBackend()).report()
        self.assertFalse(report["ok"])
        self.assertTrue(report["problems"])
        joined = " ".join(report["problems"])
        self.assertIn("set", joined)
        self.assertIn("keys", joined)

    def test_none_backend_fails(self):
        report = BackendDoctor(None).report()
        self.assertFalse(report["ok"])
        self.assertEqual(report["problems"], ["backend is None"])
        self.assertEqual(report["keys"], [])
        self.assertEqual(report["reserved_keys"], [])

    def test_reserved_key_with_wrong_structure_is_a_problem(self):
        backend = InMemoryBackend({"__core_identity__": "not-a-dict"})
        report = BackendDoctor(backend).report()
        self.assertFalse(report["ok"])
        self.assertEqual(report["reserved_keys"], ["__core_identity__"])
        self.assertTrue(any("__core_identity__" in p for p in report["problems"]))

    def test_keys_returning_non_list_is_a_problem(self):
        report = BackendDoctor(WrongKeysBackend({"a": 1})).report()
        self.assertFalse(report["ok"])
        self.assertTrue(any("expected list" in p for p in report["problems"]))

    def test_scoped_and_checkpoint_backends_are_healthy(self):
        scoped = ScopedBackend(InMemoryBackend(), "agent.one")
        scoped.set("__core_persona__", {"style": "direct"})
        self.assertTrue(BackendDoctor(scoped).report()["ok"])

        checkpoint = CheckpointBackend(FakeStore({"__core_runs__": {"items": {}}}))
        report = BackendDoctor(checkpoint).report()
        # FakeStore has no keys(): diagnosis falls back to its .data mapping
        self.assertTrue(report["ok"])
        self.assertEqual(report["keys"], ["__core_runs__"])
        self.assertEqual(report["reserved_keys"], ["__core_runs__"])

    def test_report_is_read_only(self):
        backend = InMemoryBackend({"__core_tasks__": {"items": {}}})
        before = backend.snapshot()
        BackendDoctor(backend).report()
        self.assertEqual(backend.snapshot(), before)


class KeyPrefixesTests(unittest.TestCase):
    def test_expected_prefixes_present(self):
        expected = {
            "__core_identity__", "__core_persona__", "__core_intent__",
            "__core_devices__", "__core_tasks__", "__core_runs__",
            "__devices__", "__device_cursors__", "__events__", "__memory__",
            "__capabilities__",
        }
        self.assertEqual(set(KEY_PREFIXES), expected)
        self.assertEqual(len(KEY_PREFIXES), len(set(KEY_PREFIXES)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
