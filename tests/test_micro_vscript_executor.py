"""VScript executor parity with the direct runtime."""
from __future__ import annotations

import io

import pytest

from pyvdisk import vscript
from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.executors.vscript import VScriptExecutor
from pyvdisk.micro.manifest import ProgramManifest
from pyvdisk.micro.protocol import ExecutionRequest


def _manifest():
    return ProgramManifest(
        program_id="demo",
        format="vscript",
        architecture="host",
        abi="ms-abi-1",
        entry="<request>",
        runtime="vscript",
        runtime_version="0.1",
    )


def test_executor_matches_direct_runtime_output():
    source = 'language "1.0"; print("hello from vscript");'
    direct = io.StringIO()
    vscript.run(source, stdout=direct)
    result = VScriptExecutor().submit(_manifest(), ExecutionRequest(program_id="demo", source=source))
    assert result.status == "succeeded"
    assert result.exit_code == 0
    assert result.stdout == direct.getvalue()


def test_executor_passes_arguments():
    source = 'language "1.0"; print(arg("name"));'
    result = VScriptExecutor().submit(
        _manifest(),
        ExecutionRequest(program_id="demo", source=source, parameters={"name": "Ada"}),
    )
    assert result.status == "succeeded"
    assert result.stdout.strip() == "Ada"


def test_executor_reports_compile_failure():
    result = VScriptExecutor().submit(
        _manifest(),
        ExecutionRequest(program_id="demo", source='language "1.0"; let x = ;'),
    )
    assert result.status == "failed"
    assert result.exit_code != 0
    assert result.error


def test_executor_requires_a_source():
    with pytest.raises(MSError) as info:
        VScriptExecutor().submit(_manifest(), ExecutionRequest(program_id="demo"))
    assert info.value.code is ErrorCode.MS_EINVAL
