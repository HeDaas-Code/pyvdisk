#!/usr/bin/env python3
"""Run the embedding example as a subprocess and check what it printed."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(REPO_ROOT, "examples", "embed_agent_core.py")


class EmbedExampleTests(unittest.TestCase):
    def run_example(self, encoding="utf-8"):
        return subprocess.run(
            [sys.executable, EXAMPLE],
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=180,
            env=dict(os.environ, PYTHONIOENCODING=encoding),
            encoding=encoding,
        )

    def test_example_exits_clean_and_reports_pass(self):
        proc = self.run_example()
        self.assertEqual(proc.returncode, 0,
                         "example exited {0}\nstdout:\n{1}\nstderr:\n{2}".format(
                             proc.returncode, proc.stdout, proc.stderr))
        self.assertIn("EMBED DEMO: PASS", proc.stdout)
        self.assertNotIn("EMBED DEMO: FAIL", proc.stdout)
        self.assertIn("用户偏好紧凑表格", proc.stdout)

    def test_redirected_output_with_legacy_encoding(self):
        proc = self.run_example("cp1252")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("EMBED DEMO: PASS", proc.stdout)
        self.assertIn(r"\u7528\u6237", proc.stdout)

    def test_example_reports_identity_and_enough_acts(self):
        proc = self.run_example()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("agent_id", proc.stdout)
        ok_lines = [line for line in proc.stdout.splitlines() if line.startswith("[ok] ")]
        self.assertGreaterEqual(len(ok_lines), 5,
                                "expected >=5 [ok] lines, got:\n{0}".format(proc.stdout))


if __name__ == "__main__":
    unittest.main()
