#!/usr/bin/env python3
"""蜂群并行编码的文件所有权检查。

矩阵格式（JSON）：agent 名 -> 该 agent 独占的文件/目录列表::

    {
      "core-state": ["pyvdisk/core/state.py", "tests/test_core_state.py"],
      "docs": ["docs/", "CHANGELOG.md"]
    }

检查项：

1. 同一文件被两个 agent 声明 -> ``CONFLICT: file <- agentA, agentB``
2. ``--changed``：用 ``git status --porcelain`` 取已改动文件，检出
   同一文件被多个 agent 声明，以及改动文件不在任何 agent 名下
   （``UNOWNED: file``）

用法::

    python tools/swarm_check.py --matrix tools/ownership.json
    python tools/swarm_check.py --matrix tools/ownership.json --changed
    python tools/swarm_check.py --matrix tools/ownership.json --init

退出码：无问题 -> 0；有冲突/无主文件 -> 1。
纯标准库，无第三方依赖；在仓库任意子目录运行都会向上查找 pyproject.toml
定位仓库根。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

# --------------------------------------------------------------------------
# 默认矩阵：对应团队任务树 tree-ed5ba836e0b516ef
# --------------------------------------------------------------------------
DEFAULT_OWNERSHIP = {
    "core-state": [
        "pyvdisk/core/__init__.py",
        "pyvdisk/core/state.py",
        "pyvdisk/core/records.py",
        "pyvdisk/core/schema.py",
        "pyvdisk/core/capability.py",
        "pyvdisk/core/policy.py",
        "tests/test_core_schema.py",
        "tests/test_core_state.py",
        "tests/test_core_records.py",
        "tests/test_capability_registry.py",
        "tests/test_policy.py",
        "tests/fixtures_agent_core.py",
    ],
    "core-events": [
        "pyvdisk/core/events.py",
        "pyvdisk/core/event_log.py",
        "tests/test_event_replay.py",
    ],
    "proto-envelope": [
        "pyvdisk/protocol/__init__.py",
        "pyvdisk/protocol/envelopes.py",
        "pyvdisk/protocol/topics.py",
        "tests/test_protocol_envelopes.py",
    ],
    "proto-lifecycle": [
        "pyvdisk/protocol/lifecycle.py",
        "pyvdisk/protocol/node.py",
        "tests/test_protocol_lifecycle.py",
    ],
    "rt-task": [
        "pyvdisk/runtime/__init__.py",
        "pyvdisk/runtime/task.py",
        "pyvdisk/runtime/tasks.py",
        "tests/test_task_runtime.py",
        "tests/test_task_recovery.py",
    ],
    "rt-dispatch": [
        "pyvdisk/runtime/dispatch.py",
        "pyvdisk/runtime/actions.py",
        "tests/test_action_dispatch.py",
    ],
    "dev-registry": [
        "pyvdisk/device/__init__.py",
        "pyvdisk/device/registry.py",
        "pyvdisk/device/local.py",
        "tests/test_device_agent.py",
    ],
    "dev-remote": [
        "pyvdisk/device/remote.py",
        "pyvdisk/device/sync.py",
        "pyvdisk/device/transport.py",
        "tests/test_device_reconnect.py",
        "tests/test_e2e_cross_device.py",
    ],
    "mem-store": [
        "pyvdisk/memory/__init__.py",
        "pyvdisk/memory/store.py",
        "pyvdisk/memory/conflict.py",
        "tests/test_memory_records.py",
    ],
    "mem-context": [
        "pyvdisk/memory/context.py",
        "tests/test_memory_context.py",
    ],
    "gate-tools": [
        "tools/phase_gate.py",
        "tools/swarm_check.py",
        "tools/ownership.json",
        "pyproject.toml",
        "uv.lock",
    ],
    "docs": [
        "docs/",
        "examples/",
        "README.md",
        "CHANGELOG.md",
        "MANIFEST.in",
    ],
}


# --------------------------------------------------------------------------
# 仓库根定位（向上查找 pyproject.toml）
# --------------------------------------------------------------------------
def find_root(start=None):
    here = Path(start or Path.cwd()).resolve()
    candidates = [here, *here.parents, Path(__file__).resolve().parent.parent]
    fallback = None
    for cand in candidates:
        pyproject = cand / "pyproject.toml"
        if not pyproject.is_file():
            continue
        if (cand / ".git").exists() or (cand / "pyvdisk").is_dir():
            return cand
        if fallback is None:
            fallback = cand
    if fallback is not None:
        return fallback
    raise SystemExit("cannot locate repository root (no pyproject.toml above %s)" % here)


ROOT = find_root()


# --------------------------------------------------------------------------
# 路径归一化与归属判定
# --------------------------------------------------------------------------
def normalize(path):
    path = str(path).strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/") if path.rstrip("/") and not path.endswith("/") else path


def is_dir_entry(path):
    return path.endswith("/")


def strip_dir_slash(path):
    return path[:-1] if path.endswith("/") else path


def matches(entry, path):
    """entry 可能是文件或目录（以 / 结尾）。"""
    dir_entry = is_dir_entry(entry)
    base = strip_dir_slash(entry)
    if not base:
        return False
    if path == base:
        return True
    if dir_entry:
        return path.startswith(base + "/")
    return False


def load_matrix(path, init=False):
    path = Path(path)
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    if path.is_dir():
        raise SystemExit("matrix path is a directory: %s" % path)

    if not path.exists():
        if not init:
            raise SystemExit(
                "matrix not found: %s\nrun with --init to generate the default matrix" % path
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(DEFAULT_OWNERSHIP, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print("INIT: wrote default matrix -> %s" % path)
    elif init:
        print("INIT: matrix already exists, left unchanged -> %s" % path)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit("matrix is not valid JSON: %s (%s)" % (path, exc))

    if not isinstance(data, dict):
        raise SystemExit("matrix must be a JSON object: agent -> [paths]")

    matrix = {}
    for agent, entries in data.items():
        if isinstance(entries, str):
            entries = [entries]
        if not isinstance(entries, list):
            raise SystemExit("agent %r must map to a list of paths" % agent)
        matrix[str(agent)] = [normalize(e) for e in entries if str(e).strip()]
    return path, matrix


# --------------------------------------------------------------------------
# 检查
# --------------------------------------------------------------------------
def owners_index(matrix):
    """规范化路径 -> agent 列表（同一 agent 的重复声明只算一次）。"""
    index = defaultdict(list)
    for agent in sorted(matrix):
        seen = set()
        for entry in matrix[agent]:
            key = strip_dir_slash(entry) + ("/" if is_dir_entry(entry) else "")
            if key in seen:
                continue
            seen.add(key)
            index[key].append(agent)
    return index


def duplicate_declarations(index):
    problems = []
    for entry in sorted(index):
        agents = index[entry]
        if len(set(agents)) > 1:
            problems.append(("CONFLICT", entry, agents))
    return problems


def owners_of(path, index):
    owners = []
    for entry, agents in index.items():
        if matches(entry, path):
            for agent in agents:
                if agent not in owners:
                    owners.append(agent)
    return owners


def git_changed_files():
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "-z"],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise SystemExit("cannot run git: %s" % exc)
    if proc.returncode != 0:
        raise SystemExit("git status failed: %s" % proc.stderr.decode("utf-8", "replace").strip())

    raw = proc.stdout.decode("utf-8", "replace")
    parts = [chunk for chunk in raw.split("\0") if chunk]
    changed = []
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        status = entry[:2]
        path = entry[3:] if len(entry) > 3 else ""
        # 重命名/复制：-z 模式下紧随其后的是原路径
        if "R" in status or "C" in status:
            if index < len(parts):
                index += 1
        if not path:
            continue
        if path.startswith('"') and path.endswith('"'):
            path = path[1:-1]
        changed.append((status, normalize(path)))
    return changed


def expand_untracked(entries):
    """``git status`` 对未跟踪目录只给一行 ``dir/``，展开成具体文件。"""
    has_dir = any(path.endswith("/") for _, path in entries)
    if not has_dir:
        return entries
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        untracked = [normalize(p) for p in proc.stdout.decode("utf-8", "replace").split("\0") if p]
    except OSError:
        untracked = []

    expanded = []
    for status, path in entries:
        if path.endswith("/"):
            children = [p for p in untracked if p.startswith(path)]
            if children:
                for child in children:
                    expanded.append((status, child))
                continue
        expanded.append((status, path))
    # 去重，保持顺序
    seen = set()
    result = []
    for status, path in expanded:
        if path in seen:
            continue
        seen.add(path)
        result.append((status, path))
    return result


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="swarm_check.py",
        description="蜂群并行编码的文件所有权冲突检查（矩阵 + git 已改动文件）。",
        epilog="退出码：OK=0，CONFLICT/UNOWNED=1。",
    )
    parser.add_argument(
        "--matrix",
        default="tools/ownership.json",
        metavar="PATH",
        help="所有权矩阵 JSON，默认 tools/ownership.json",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="结合 git status --porcelain 检查已改动文件的归属",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="矩阵不存在时生成默认矩阵（存在则不覆盖）",
    )
    args = parser.parse_args(argv)

    matrix_path, matrix = load_matrix(args.matrix, init=args.init)
    index = owners_index(matrix)

    problems = duplicate_declarations(index)
    checked_entries = len(index)
    changed_count = 0

    if args.changed:
        entries = expand_untracked(git_changed_files())
        changed_count = len(entries)
        for status, path in entries:
            owners = owners_of(path, index)
            if len(owners) > 1:
                problems.append(("CONFLICT", path, owners))
            elif not owners:
                problems.append(("UNOWNED", path, []))

    # 去重（重复声明与 changed 会重叠）
    unique = []
    seen = set()
    for kind, path, agents in problems:
        key = (kind, strip_dir_slash(path), tuple(agents))
        if key in seen:
            continue
        seen.add(key)
        unique.append((kind, path, agents))

    print(
        "matrix: %s (%d agents, %d entries)%s"
        % (
            matrix_path,
            len(matrix),
            checked_entries,
            "; changed files: %d" % changed_count if args.changed else "",
        )
    )

    conflicts = [p for p in unique if p[0] == "CONFLICT"]
    unowned = [p for p in unique if p[0] == "UNOWNED"]

    for kind, path, agents in conflicts:
        print("CONFLICT: %s <- %s" % (path, ", ".join(agents)))
    for kind, path, agents in unowned:
        print("UNOWNED: %s <- (no agent)" % path)

    if not unique:
        print("OK")
        return 0

    print(
        "summary: %d conflict(s), %d unowned file(s)"
        % (len(conflicts), len(unowned))
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
