#!/usr/bin/env python3
"""阶段门禁：PyVDisk Agent Core（P0-P7）。

每个阶段跑四项检查，全部记录：

1. 阶段目标测试   ``python -m pytest -q <该阶段测试文件>``
2. 全量测试        ``python -m pytest -q``
3. 零依赖导入      ``import pyvdisk, pyvdisk.core.records, pyvdisk.core.schema``
                   并断言 ``importlib.metadata.requires("pyvdisk")`` 里没有
                   非 ``extra ==`` 的运行时依赖
4. 编译检查        ``python -m compileall -q pyvdisk``

阶段收敛规则：必须连续两次全绿（``--twice``）。

用法::

    python tools/phase_gate.py --phase P0
    python tools/phase_gate.py --phase P1 --twice
    python tools/phase_gate.py --phase all --json

退出码：全部 PASS -> 0；任一 FAIL -> 1；全部 SKIP -> 2。
纯标准库，无第三方依赖；在仓库任意子目录运行都会向上查找 pyproject.toml
定位仓库根。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

# --------------------------------------------------------------------------
# 阶段 -> 测试文件
# --------------------------------------------------------------------------
PHASES = {
    "P0": ["tests/test_core_schema.py", "tests/test_core_state.py"],
    "P1": [
        "tests/test_protocol_envelopes.py",
        "tests/test_protocol_lifecycle.py",
        "tests/test_event_replay.py",
    ],
    "P2": [
        "tests/test_task_runtime.py",
        "tests/test_action_dispatch.py",
        "tests/test_task_recovery.py",
    ],
    "P3": ["tests/test_device_agent.py", "tests/test_device_reconnect.py"],
    "P4": ["tests/test_memory_records.py", "tests/test_memory_context.py"],
    "P5": ["tests/test_e2e_cross_device.py"],
    "P6": [
        "tests/test_agent_public_api.py",
        "tests/test_agent_embedding.py",
        "tests/test_agent_backends.py",
        "tests/test_agent_cli.py",
        "tests/test_agent_recovery.py",
        "tests/test_embed_example.py",
    ],
    "P7": [
        "tests/test_agent_backends.py",
        "tests/test_agent_recovery.py",
        "tests/test_agent_backend_injection.py",
    ],
}

PHASE_ORDER = ["P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7"]

_STATUS_COLUMN = 19  # label + 空格 + 点号占满的列宽

ZERO_DEP_MODULES = ["pyvdisk", "pyvdisk.core.records", "pyvdisk.core.schema"]

ZERO_DEP_CODE = r"""
import importlib
import sys

MODULES = %r
for name in MODULES:
    importlib.import_module(name)

try:
    from importlib import metadata as importlib_metadata
except ImportError:  # pragma: no cover - py3.7 之前
    import importlib_metadata  # type: ignore

def _extras_only(req):
    # Requires-Dist 里的可选依赖带 `extra == "name"` 标记，不算运行时依赖。
    return "extra ==" in req

def _from_metadata():
    reqs = importlib_metadata.requires("pyvdisk")
    if reqs is None:
        return None, "requires is None"
    return [r for r in reqs if not _extras_only(r)], "importlib.metadata"

def _from_pyproject():
    import re
    text = open("pyproject.toml", "r", encoding="utf-8").read()
    try:
        import tomllib  # py3.11+
    except ImportError:  # py3.9/3.10
        tomllib = None
    if tomllib is not None:
        with open("pyproject.toml", "rb") as fh:
            data = tomllib.load(fh)
        deps = list(data.get("project", {}).get("dependencies", []) or [])
        return deps, "pyproject.toml"
    match = re.search(r"^\s*dependencies\s*=\s*\[(.*?)\]", text, re.S | re.M)
    if not match:
        return None, "pyproject.toml (dependencies not found)"
    body = match.group(1)
    return [item for item in re.findall(r'"([^"]+)"', body) if item.strip()], "pyproject.toml"

bad, source = _from_metadata()
if bad is None:
    bad, source = _from_pyproject()

if bad is None:
    sys.exit("cannot determine runtime dependencies")

bad = [r for r in bad if r.strip()]
if bad:
    sys.exit("third-party runtime dependency declared via %%s: %%s" %% (source, ", ".join(bad)))
print("no runtime dependencies (%%s)" %% source)
"""  # %r

PYTEST_SUMMARY_RE = re.compile(
    r"\b(\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|deselected)"
    r"(?:,\s*\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|deselected|warning|warnings))*)\b"
)


# --------------------------------------------------------------------------
# 仓库根定位
# --------------------------------------------------------------------------
def find_root(start=None):
    """向上查找 pyproject.toml 定位仓库根。"""
    candidates = []
    here = Path(start or Path.cwd()).resolve()
    candidates.append(here)
    candidates.extend(here.parents)
    script_parent = Path(__file__).resolve().parent.parent
    candidates.append(script_parent)

    fallback = None
    for cand in candidates:
        pyproject = cand / "pyproject.toml"
        if not pyproject.is_file():
            continue
        if (cand / "pyvdisk").is_dir():
            return cand
        if fallback is None:
            fallback = cand
    if fallback is not None:
        return fallback
    raise SystemExit("cannot locate repository root (no pyproject.toml above %s)" % here)


ROOT = find_root()


# --------------------------------------------------------------------------
# 解释器选择：优先 sys.executable，缺 pytest 时回退到 .venv
# --------------------------------------------------------------------------
def _python_ok(executable):
    try:
        proc = subprocess.run(
            [executable, "-c", "import pytest"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def pick_python():
    if _python_ok(sys.executable):
        return sys.executable
    for rel in ("bin/python", "bin/python3", "Scripts/python.exe"):
        cand = ROOT / ".venv" / rel
        if cand.is_file() and _python_ok(str(cand)):
            return str(cand)
    return sys.executable


PYTHON = None  # 惰性解析，--help 不付代价


def python_executable():
    global PYTHON
    if PYTHON is None:
        PYTHON = pick_python()
    return PYTHON


# --------------------------------------------------------------------------
# 执行与解析
# --------------------------------------------------------------------------
def _run(cmd, timeout=1800):
    started = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        output = proc.stdout or ""
        returncode = proc.returncode
    except subprocess.TimeoutExpired as exc:
        output = (exc.output or "")
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        output += "\n[timeout] %s s" % timeout
        returncode = 124
    except OSError as exc:
        output = "[oserror] %s" % exc
        returncode = 127
    return {
        "command": " ".join(cmd),
        "returncode": returncode,
        "passed": returncode == 0,
        "duration_ms": int((time.time() - started) * 1000),
        "output_tail": output[-4000:],
    }


def parse_pytest_summary(tail):
    """从 pytest 输出尾部提取 ``538 passed, 4 skipped`` 这样的摘要。"""
    if not tail:
        return ""
    lines = [line.strip(" =") for line in tail.splitlines() if line.strip()]
    for line in reversed(lines):
        if " in " in line:
            line = line.split(" in ")[0].strip(" =")
        if PYTEST_SUMMARY_RE.search(line):
            return line
    for line in reversed(lines):
        if "no tests ran" in line:
            return "no tests ran"
        if line.startswith("ERROR") or line.startswith("error:"):
            return line
    return ""


def _check(name, cmd, timeout=1800):
    result = _run(cmd, timeout=timeout)
    result["name"] = name
    result["status"] = "PASS" if result["passed"] else "FAIL"
    result["detail"] = ""
    result["summary"] = parse_pytest_summary(result.get("output_tail", ""))
    return result


def _skipped(name, detail):
    """SKIP 不跑子进程：没东西可跑，也不该伪造一条命令。"""
    return {
        "name": name,
        "command": None,
        "returncode": None,
        "passed": False,
        "status": "SKIP",
        "duration_ms": 0,
        "output_tail": "",
        "detail": detail,
        "summary": "",
    }


# --------------------------------------------------------------------------
# 四项检查
# --------------------------------------------------------------------------
def check_target_tests(phase, timeout):
    files = PHASES[phase]
    name = "target tests"
    if not files:
        return _skipped(name, "%s 无专属测试文件，全量套件即目标（以 full suite 为准）" % phase)
    missing = [rel for rel in files if not (ROOT / rel).exists()]
    if missing:
        return _skipped(
            name,
            "缺失 %d/%d 个测试文件: %s" % (len(missing), len(files), ", ".join(missing)),
        )
    cmd = [python_executable(), "-m", "pytest", "-q"] + list(files)
    return _check(name, cmd, timeout=timeout)


def check_full_suite(timeout):
    return _check("full suite", [python_executable(), "-m", "pytest", "-q"], timeout=timeout)


def check_zero_dep(timeout):
    return _check("zero-dep import", [python_executable(), "-c", ZERO_DEP_CODE % ZERO_DEP_MODULES], timeout=timeout)


def check_compileall(timeout):
    return _check("compileall", [python_executable(), "-m", "compileall", "-q", "pyvdisk"], timeout=timeout)


# --------------------------------------------------------------------------
# 阶段 / 汇总
# --------------------------------------------------------------------------
def run_phase(phase, timeout=1800):
    started = time.time()
    checks = [
        check_target_tests(phase, timeout),
        check_full_suite(timeout),
        check_zero_dep(timeout),
        check_compileall(timeout),
    ]
    statuses = [c["status"] for c in checks]
    if all(s == "SKIP" for s in statuses):
        status = "SKIP"
    elif "FAIL" in statuses:
        status = "FAIL"
    else:
        status = "PASS"
    return {
        "phase": phase,
        "status": status,
        "checks": checks,
        "duration_ms": int((time.time() - started) * 1000),
    }


def format_line(phase, label, payload):
    """``[P0] target tests ...... PASS (2 files, 37 passed)``"""
    dots = "." * max(3, _STATUS_COLUMN - len(label) - 1)
    return "[%s] %s %s %s" % (phase, label, dots, payload)


def status_payload(phase, check):
    status = check["status"]
    label = check["name"]

    if status == "SKIP":
        return "SKIP (%s)" % (check.get("detail") or "skipped")

    if status == "PASS":
        if label == "target tests":
            files = len(PHASES[phase])
            summary = check.get("summary") or ""
            if summary:
                return "PASS (%d files, %s)" % (files, summary)
            return "PASS (%d files)" % files
        if label == "full suite":
            return "PASS (%s)" % (check.get("summary") or "pytest exit 0")
        return "PASS"

    summary = check.get("summary") or ""
    if summary:
        return "FAIL (%s)" % summary
    return "FAIL (rc=%s)" % check.get("returncode", 1)


def print_phase(phase, result):
    for check in result["checks"]:
        print(format_line(phase, check["name"], status_payload(phase, check)))
    print(format_line(phase, "GATE", result["status"]))


def run_once(phases, timeout, emit=True):
    round_started = time.time()
    results = []
    for phase in phases:
        result = run_phase(phase, timeout=timeout)
        results.append(result)
        if emit:
            print_phase(phase, result)
            if len(phases) > 1:
                print("")
    statuses = [r["status"] for r in results]
    if all(s == "SKIP" for s in statuses):
        status = "SKIP"
    elif any(s == "FAIL" for s in statuses):
        status = "FAIL"
    else:
        status = "PASS"
    return {
        "status": status,
        "phases": results,
        "duration_ms": int((time.time() - round_started) * 1000),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="phase_gate.py",
        description="PyVDisk Agent Core 阶段门禁（P0-P7）：目标测试 + 全量测试 + 零依赖导入 + compileall。",
        epilog="退出码：全部 PASS=0，任一 FAIL=1，全部 SKIP=2。",
    )
    parser.add_argument(
        "--phase",
        required=True,
        metavar="PHASE",
        help="阶段名：%s 或 all" % ", ".join(PHASE_ORDER),
    )
    parser.add_argument(
        "--twice",
        action="store_true",
        help="连续跑两轮，两轮都 PASS 才输出 GATE CONVERGED",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON（phase/checks/status/duration_ms）")
    parser.add_argument(
        "--timeout",
        type=float,
        default=1800.0,
        metavar="SECONDS",
        help="单条子进程超时，默认 1800 秒",
    )
    args = parser.parse_args(argv)

    phase_arg = args.phase.strip()
    if phase_arg.lower() == "all":
        phases = list(PHASE_ORDER)
    else:
        normalized = phase_arg.upper()
        if normalized not in PHASES:
            parser.error("unknown phase %r (choose from %s or all)" % (args.phase, ", ".join(PHASE_ORDER)))
        phases = [normalized]

    rounds = []
    round_count = 2 if args.twice else 1
    for index in range(1, round_count + 1):
        if not args.json:
            if round_count > 1:
                print("=== round %d/%d ===" % (index, round_count))
        result = run_once(phases, args.timeout, emit=not args.json)
        result["round"] = index
        rounds.append(result)

    converged = all(r["status"] == "PASS" for r in rounds)
    final_status = rounds[-1]["status"]

    if args.twice:
        if not args.json:
            print("")
            print("GATE %s" % ("CONVERGED" if converged else "NOT CONVERGED"))
        top_status = "CONVERGED" if converged else "NOT CONVERGED"
    else:
        top_status = final_status

    if args.twice:
        exit_code = 0 if converged else (2 if all(r["status"] == "SKIP" for r in rounds) else 1)
    else:
        exit_code = {"PASS": 0, "SKIP": 2}.get(final_status, 1)

    if args.json:
        payload = {
            "phase": phase_arg if phase_arg.lower() != "all" else "all",
            "phases": phases,
            "twice": bool(args.twice),
            "status": top_status,
            "converged": converged,
            "duration_ms": sum(r["duration_ms"] for r in rounds),
            "python": python_executable(),
            "root": str(ROOT),
            "rounds": rounds,
            "checks": rounds[-1]["phases"][0]["checks"] if len(phases) == 1 else [],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
