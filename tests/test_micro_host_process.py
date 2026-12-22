"""Host process executor: stdout, timeout, cwd/env and artifacts."""
from __future__ import annotations

import sys

from pyvdisk.micro.executors.host_process import HostProcessExecutor
from pyvdisk.micro.manifest import ProgramManifest
from pyvdisk.micro.protocol import ExecutionLimits, ExecutionRequest


def _manifest(entry=None):
    return ProgramManifest(
        program_id="native-demo",
        format="native",
        architecture="host",
        abi="ms-abi-1",
        entry=entry or sys.executable,
        runtime="native",
        runtime_version="0.1",
    )


def test_stdout_and_exit_code():
    result = HostProcessExecutor().submit(
        _manifest(),
        ExecutionRequest(program_id="native-demo", argv=("-c", "print('native-ok')")),
    )
    assert result.status == "succeeded"
    assert result.exit_code == 0
    assert result.stdout.strip() == "native-ok"


def test_nonzero_exit_is_a_failure():
    result = HostProcessExecutor().submit(
        _manifest(),
        ExecutionRequest(program_id="native-demo", argv=("-c", "raise SystemExit(3)")),
    )
    assert result.status == "failed"
    assert result.exit_code == 3


def test_timeout_kills_the_process():
    result = HostProcessExecutor().submit(
        _manifest(),
        ExecutionRequest(
            program_id="native-demo",
            argv=("-c", "import time; time.sleep(10)"),
            limits=ExecutionLimits(wall_ms=150),
        ),
    )
    assert result.status == "timed_out"
    assert result.exit_code == 124


def test_cwd_and_environment():
    code = "import os; print(os.getcwd()); print(os.environ.get('DEMO_ENV'))"
    result = HostProcessExecutor().submit(
        _manifest(),
        ExecutionRequest(program_id="native-demo", argv=("-c", code), env={"DEMO_ENV": "value"}),
    )
    assert result.status == "succeeded"
    lines = result.stdout.splitlines()
    assert lines[0] != "/"
    assert lines[1] == "value"


def test_output_artifacts_are_reported():
    code = "from pathlib import Path; Path('output/result.txt').write_text('artifact')"
    result = HostProcessExecutor().submit(
        _manifest(),
        ExecutionRequest(program_id="native-demo", argv=("-c", code)),
    )
    assert result.status == "succeeded"
    assert result.artifacts
    assert result.artifacts[0]["path"] == "/output/result.txt"
    assert result.artifacts[0]["size"] == len("artifact")
