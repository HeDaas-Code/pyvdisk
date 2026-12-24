"""Public API contract tests for the embeddable core (``pyvdisk.agent``).

These pin what a host application is allowed to rely on: the import surface, the
configuration object, the service facades and the failure modes. They never
start a listener or a background thread.
"""
import unittest

import pyvdisk.agent as agent
from pyvdisk.agent import (
    AgentCore,
    AgentCoreConfig,
    AgentCoreError,
    ContextService,
    DeviceService,
    EventService,
    MemoryService,
    TaskService,
)


class ImportSurfaceTests(unittest.TestCase):
    def test_public_names_are_exported(self):
        for name in ("AgentCore", "AgentCoreConfig", "AgentCoreError",
                     "DeviceService", "TaskService", "MemoryService",
                     "EventService", "ContextService"):
            self.assertIn(name, agent.__all__)
            self.assertTrue(hasattr(agent, name), name)

    def test_core_exposes_context_manager(self):
        self.assertTrue(hasattr(AgentCore, "__enter__"))
        self.assertTrue(hasattr(AgentCore, "__exit__"))

    def test_service_accessors_are_declared(self):
        for attr in ("devices", "tasks", "memory", "events", "context"):
            self.assertTrue(hasattr(AgentCore, attr), attr)
        self.assertTrue(callable(getattr(AgentCore, "close")))
        self.assertTrue(callable(getattr(AgentCore, "snapshot")))

    def test_open_needs_a_target(self):
        with self.assertRaises(AgentCoreError):
            AgentCore.open()

    def test_open_rejects_path_and_disk_together(self):
        with self.assertRaises(AgentCoreError):
            AgentCore.open("/tmp/never.vdisk", disk=object())


class ConfigTests(unittest.TestCase):
    def test_defaults_are_usable(self):
        config = AgentCoreConfig().validate()
        self.assertEqual(config.display_name, "Agent")
        self.assertTrue(config.auto_create)
        self.assertGreater(config.size_bytes, 0)
        self.assertEqual(config.memory_policy, "newest_wins")
        self.assertIsNone(config.default_device)

    def test_blank_display_name_rejected(self):
        with self.assertRaises(AgentCoreError):
            AgentCoreConfig(display_name="   ").validate()

    def test_non_positive_size_rejected(self):
        with self.assertRaises(AgentCoreError):
            AgentCoreConfig(size_bytes=0).validate()

    def test_bool_size_rejected(self):
        with self.assertRaises(AgentCoreError):
            AgentCoreConfig(size_bytes=True).validate()

    def test_config_is_frozen(self):
        config = AgentCoreConfig()
        with self.assertRaises(Exception):
            config.display_name = "other"  # frozen dataclass


class ClosedCoreTests(unittest.TestCase):
    def test_close_is_idempotent_and_reported(self):
        class _Disk:
            checkpoints = None          # replaced by the facade under test
        # A real core is covered in test_agent_embedding; here we only assert the
        # closed flag semantics on a minimal object.
        core = object.__new__(AgentCore)
        core.closed = False
        core.state = type("S", (), {"close": lambda self: None})()
        core.disk = None
        core._owns_disk = False
        AgentCore.close(core)
        self.assertTrue(core.closed)
        AgentCore.close(core)           # second close must not raise
        self.assertTrue(core.closed)

    def test_repr_tolerates_missing_identity(self):
        core = object.__new__(AgentCore)
        core.closed = True
        core.state = type("S", (), {"load_identity": lambda self: None})()
        self.assertIn("no identity", repr(core))


if __name__ == "__main__":
    unittest.main()
