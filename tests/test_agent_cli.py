"""Tests for the optional Agent Core CLI adapter (pyvdisk.agent_cli)."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from pyvdisk.agent_cli import main

SIZE_BYTES = 8 * 1024 * 1024


class AgentCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.image = os.path.join(self._tmp.name, "echo.vdisk")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def _init(self, name="Echo"):
        code, out = self._run([
            "init", self.image, "--name", name, "--size-bytes", str(SIZE_BYTES),
        ])
        self.assertEqual(code, 0, out)
        return out

    # -- init ---------------------------------------------------------------

    def test_init_creates_image_and_prints_agent_id(self):
        out = self._init("Echo")
        self.assertTrue(os.path.exists(self.image))
        self.assertIn("agent_id:", out)
        agent_id = out.split("agent_id:", 1)[1].splitlines()[0].strip()
        self.assertTrue(agent_id.startswith("agent."), agent_id)
        self.assertIn("display_name: Echo", out)

    def test_init_twice_fails_without_overwriting(self):
        self._init()
        before = os.path.getsize(self.image)
        code, _ = self._run([
            "init", self.image, "--name", "Other", "--size-bytes", str(SIZE_BYTES),
        ])
        self.assertEqual(code, 1)
        self.assertEqual(os.path.getsize(self.image), before)

    # -- status -------------------------------------------------------------

    def test_status_human_output_contains_agent_id(self):
        init_out = self._init("Echo")
        agent_id = init_out.split("agent_id:", 1)[1].splitlines()[0].strip()
        code, out = self._run(["status", self.image])
        self.assertEqual(code, 0, out)
        self.assertIn(agent_id, out)
        self.assertIn("continuity_id:", out)
        self.assertIn("persona_version:", out)
        self.assertIn("devices:", out)
        self.assertIn("memory_records:", out)

    def test_status_json_parses_with_all_fields(self):
        self._init("Echo")
        code, out = self._run(["status", self.image, "--json"])
        self.assertEqual(code, 0, out)
        report = json.loads(out)
        for field in ("image", "agent_id", "continuity_id", "display_name",
                      "persona", "devices", "tasks", "events", "memory"):
            self.assertIn(field, report)
        self.assertTrue(report["agent_id"].startswith("agent."))
        self.assertEqual(report["display_name"], "Echo")
        self.assertIsInstance(report["persona"]["version"], int)
        self.assertEqual(report["devices"]["count"], 0)
        self.assertEqual(report["tasks"]["count"], 0)
        self.assertIn("completed", report["tasks"]["by_status"])
        self.assertEqual(report["events"]["topic_count"], 0)
        self.assertEqual(report["memory"]["count"], 0)

    def test_status_missing_image_exits_1(self):
        code, _ = self._run(["status", self.image])
        self.assertEqual(code, 1)

    # -- doctor -------------------------------------------------------------

    def test_doctor_healthy_image_exits_0(self):
        self._init("Echo")
        code, out = self._run(["doctor", self.image])
        self.assertEqual(code, 0, out)
        self.assertIn("[ok] image:", out)
        self.assertIn("[ok] datadisk:", out)
        self.assertIn("[ok] identity:", out)
        self.assertIn("[ok] persona:", out)
        self.assertIn("[ok] core_state_keys:", out)
        self.assertNotIn("[fail]", out)

    def test_doctor_missing_path_exits_1(self):
        code, out = self._run(["doctor", os.path.join(self._tmp.name, "absent.vdisk")])
        self.assertEqual(code, 1)
        self.assertIn("[fail]", out)

    def test_doctor_json_reports_ok(self):
        self._init("Echo")
        code, out = self._run(["doctor", self.image, "--json"])
        self.assertEqual(code, 0, out)
        report = json.loads(out)
        self.assertTrue(report["ok"])
        self.assertEqual(report["failures"], 0)
        names = [c["name"] for c in report["checks"]]
        self.assertIn("identity", names)

    # -- serve --------------------------------------------------------------

    def test_serve_refuses_with_exit_code_2(self):
        self._init("Echo")
        code, out = self._run(["serve", self.image, "--port", "8765"])
        self.assertEqual(code, 2)
        self.assertIn("not implemented", out)

    # -- argparse -----------------------------------------------------------

    def test_missing_arguments_exit_2(self):
        code, _ = self._run(["init"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
