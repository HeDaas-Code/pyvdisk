#!/usr/bin/env python3
"""Machine gate for the PyVDisk micro-system phases.

Usage: python tools/phase_gate.py --phase P0
Exit code 0 only when every check passes; writes .gate/<phase>.json either way.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE_DIR = ROOT / ".gate"

PHASE_TESTS = {
    "P0": [
        "tests/test_micro_abi.py",
        "tests/test_micro_handles.py",
        "tests/test_micro_objects.py",
        "tests/test_micro_manifest.py",
        "tests/test_micro_registry.py",
    ],
    "P1": [
        "tests/test_datadisk_compensation_failures.py",
        "tests/test_datadisk_acid_crash_matrix.py",
        "tests/test_participant_compensation.py",
        "tests/test_wal_checkpoint_and_recovery.py",
    ],
    "P2": [
        "tests/test_micro_vscript_executor.py",
        "tests/test_micro_service.py",
        "tests/test_micro_syscall.py",
    ],
    "P3": [
        "tests/test_micro_wasm.py",
        "tests/test_micro_syscall_pipeline.py",
        "tests/test_micro_vfs.py",
        "tests/test_micro_checkpoint.py",
    ],
    "P4": [
        "tests/test_micro_host_process.py",
        "tests/test_micro_bridge.py",
        "tests/test_micro_closure.py",
    ],
    "P5": ["tests/test_micro_pe_loader.py"],
    "P6": ["tests/test_micro_webview.py"],
}

PHASE_IMPORTS = {
    "P0": ["pyvdisk.micro"],
    "P1": ["pyvdisk", "pyvdisk.infrastructure"],
    "P2": ["pyvdisk.micro"],
    "P3": ["pyvdisk.micro"],
    "P4": ["pyvdisk.micro"],
    "P5": ["pyvdisk.micro.pe"],
    "P6": ["pyvdisk.micro.executors.webview"],
}


def _run(cmd, timeout=1800):
    started = time.time()
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    return {
        "command": " ".join(cmd),
        "returncode": proc.returncode,
        "passed": proc.returncode == 0,
        "duration_ms": int((time.time() - started) * 1000),
        "output_tail": proc.stdout[-4000:],
    }


def _check(name, command, timeout=1800):
    result = _run(command, timeout=timeout)
    result["name"] = name
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", required=True, choices=sorted(PHASE_TESTS))
    parser.add_argument("--skip-full", action="store_true", help="skip the full test suite")
    args = parser.parse_args()
    phase = args.phase
    checks = []

    checks.append(_check("compileall", [sys.executable, "-m", "compileall", "-q", "pyvdisk"]))

    missing = [path for path in PHASE_TESTS[phase] if not (ROOT / path).exists()]
    checks.append(
        {
            "name": "phase-tests-present",
            "command": "test -f " + " ".join(PHASE_TESTS[phase]),
            "passed": not missing,
            "returncode": 0 if not missing else 1,
            "duration_ms": 0,
            "output_tail": "" if not missing else "missing: " + ", ".join(missing),
        }
    )
    if not missing:
        checks.append(
            _check(
                "phase-tests",
                [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"]
                + PHASE_TESTS[phase],
            )
        )

    if not args.skip_full:
        checks.append(
            _check(
                "full-tests",
                [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"],
            )
        )

    for module in PHASE_IMPORTS[phase]:
        code = (
            "import importlib,sys;"
            "m=importlib.import_module(%r);"
            "sys.exit(0)" % module
        )
        checks.append(_check("import:%s" % module, [sys.executable, "-c", code]))

    zero_dep = (
        "import sys, pyvdisk;"
        "blocked=[n for n in ('hnswlib','fuse','numpy','wasmtime') if n in sys.modules];"
        "sys.exit('third-party imported: '+','.join(blocked)) if blocked else sys.exit(0)"
    )
    checks.append(_check("zero-dependency-import", [sys.executable, "-c", zero_dep]))

    passed = all(item["passed"] for item in checks)
    report = {
        "phase": phase,
        "passed": passed,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "checks": checks,
    }
    GATE_DIR.mkdir(exist_ok=True)
    (GATE_DIR / ("%s.json" % phase)).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in checks:
        print("%s %s" % ("PASS" if item["passed"] else "FAIL", item["name"]))
    print("gate %s: %s" % (phase, "PASSED" if passed else "FAILED"))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
