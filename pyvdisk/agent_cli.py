"""Optional developer/operations CLI adapter for the Agent Core (Loom).

This module is an **adapter**, not part of the library contract: nothing in
``pyvdisk.agent`` imports it, and the core keeps working when this file is
removed.  It only wires argument parsing to the public core API.

    python -m pyvdisk.agent_cli init  /tmp/echo.vdisk --name Echo
    python -m pyvdisk.agent_cli status /tmp/echo.vdisk --json
    python -m pyvdisk.agent_cli doctor /tmp/echo.vdisk
    python -m pyvdisk.agent_cli serve  /tmp/echo.vdisk --port 8765

Exit codes: ``0`` success (doctor may still print warnings), ``1`` runtime
failure (missing image, unreadable state, duplicate ``init``), ``2`` argparse
usage error and the deliberately unimplemented ``serve``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

__all__ = ["main", "DEFAULT_SIZE_BYTES", "SERVE_REFUSAL"]

DEFAULT_SIZE_BYTES = 64 * 1024 * 1024

SERVE_REFUSAL = (
    "network adapter is not implemented yet; "
    "see docs/LOOM_DEVELOPMENT_PLAN.md P8"
)


# --- helpers ----------------------------------------------------------------


def _positive_int(text: str) -> int:
    try:
        value = int(text, 10)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("expected an integer, got {0!r}".format(text))
    if value <= 0:
        raise argparse.ArgumentTypeError("must be > 0, got {0}".format(value))
    return value


def _fail(message: str) -> int:
    sys.stderr.write("error: {0}\n".format(message))
    return 1


@contextmanager
def _opened_state(image: str):
    """Mount the image and expose a read-only ``CoreState`` view.

    The state container and the disk are always closed, including on error.
    """
    from .infrastructure.disk import DataDisk
    from .core.state import CoreState

    disk = DataDisk(image)
    disk.mount()
    state = CoreState(disk)
    try:
        yield disk, state
    finally:
        try:
            state.close()
        finally:
            disk.close()


def _task_status_counts(tasks) -> Dict[str, int]:
    from .core.records import TASK_STATES

    counts = {name: 0 for name in TASK_STATES}
    for task in tasks:
        counts[task.status] = counts.get(task.status, 0) + 1
    return counts


def _event_topics(disk) -> Dict[str, int]:
    from .core.events import EventBus

    bus = EventBus(disk.checkpoints)
    names = sorted(getattr(bus, "_events", {}).keys())
    return {name: bus.last_seq(name) for name in names}


def _collect_status(disk, state) -> Dict[str, Any]:
    identity = state.load_identity()
    persona = state.load_persona()
    devices = state.list_devices()
    tasks = state.list_tasks()
    topics = _event_topics(disk)

    from .memory.store import MemoryStore

    store = MemoryStore(disk.checkpoints)
    agent_id = identity.agent_id if identity is not None else None
    memories = store.list(agent_id=agent_id, active_only=False)

    return {
        "image": state.disk.path,
        "agent_id": identity.agent_id if identity is not None else None,
        "continuity_id": identity.continuity_id if identity is not None else None,
        "display_name": identity.display_name if identity is not None else None,
        "persona": {
            "version": persona.version if persona is not None else None,
            "style": persona.style if persona is not None else None,
            "language": persona.language if persona is not None else None,
        },
        "devices": {"count": len(devices)},
        "tasks": {
            "count": len(tasks),
            "by_status": _task_status_counts(tasks),
        },
        "events": {
            "topic_count": len(topics),
            "topics": topics,
        },
        "memory": {"count": len(memories)},
    }


def _print_status(report: Dict[str, Any]) -> None:
    persona = report["persona"]
    print("image: {0}".format(report["image"]))
    print("agent_id: {0}".format(report["agent_id"]))
    print("continuity_id: {0}".format(report["continuity_id"]))
    print("display_name: {0}".format(report["display_name"]))
    print("persona_version: {0} (style={1}, language={2})".format(
        persona["version"], persona["style"], persona["language"]))
    print("devices: {0}".format(report["devices"]["count"]))
    print("tasks: {0}".format(report["tasks"]["count"]))
    for status, count in sorted(report["tasks"]["by_status"].items()):
        print("  tasks[{0}]: {1}".format(status, count))
    print("event_topics: {0}".format(report["events"]["topic_count"]))
    for topic, seq in sorted(report["events"]["topics"].items()):
        print("  topic {0} last_seq={1}".format(topic, seq))
    print("memory_records: {0}".format(report["memory"]["count"]))


# --- commands ---------------------------------------------------------------


def cmd_init(args) -> int:
    from .agent import AgentCore, AgentCoreConfig

    image = args.image
    if os.path.exists(image):
        return _fail("refusing to overwrite existing image: {0}".format(image))

    config = AgentCoreConfig(
        display_name=args.name,
        agent_id=args.agent_id or "",
        size_bytes=args.size_bytes,
    )
    try:
        core = AgentCore.create(image, config)
    except Exception as exc:
        return _fail("cannot create agent image {0}: {1}".format(image, exc))
    try:
        identity = core.identity
        persona = core.persona
        print("created: {0}".format(image))
        print("agent_id: {0}".format(identity.agent_id))
        print("continuity_id: {0}".format(identity.continuity_id))
        print("display_name: {0}".format(identity.display_name))
        print("persona_version: {0}".format(persona.version if persona else None))
        print("size_bytes: {0}".format(args.size_bytes))
    finally:
        core.close()
    return 0


def cmd_status(args) -> int:
    if not os.path.exists(args.image):
        return _fail("image does not exist: {0}".format(args.image))
    try:
        with _opened_state(args.image) as (disk, state):
            report = _collect_status(disk, state)
    except Exception as exc:
        return _fail("cannot read agent image {0}: {1}".format(args.image, exc))

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_status(report)
    return 0


def cmd_doctor(args) -> int:
    from .core.state import IDENTITY_KEY, PERSONA_KEY, STATE_KEYS
    from .infrastructure.disk import DataDisk

    checks: List[Dict[str, str]] = []

    def add(name: str, level: str, detail: str) -> None:
        checks.append({"name": name, "level": level, "detail": detail})

    image = args.image
    if not os.path.exists(image):
        add("image", "fail", "not found: {0}".format(image))
        return _emit_doctor(image, checks, args.json)
    if not os.path.isfile(image):
        add("image", "fail", "not a regular file: {0}".format(image))
        return _emit_doctor(image, checks, args.json)
    add("image", "ok", "{0} ({1} bytes)".format(image, os.path.getsize(image)))

    disk = None
    try:
        disk = DataDisk(image)
        disk.mount()
        add("datadisk", "ok", "mounted, block_size={0}".format(disk.block_size))
    except Exception as exc:
        add("datadisk", "fail", "cannot mount DataDisk: {0}".format(exc))
        if disk is not None:
            try:
                disk.close()
            except Exception:
                pass
        return _emit_doctor(image, checks, args.json)

    state = None
    try:
        from .core.state import CoreState

        state = CoreState(disk)
        identity = state.load_identity()
        persona = state.load_persona()

        if identity is None:
            add("identity", "fail", "no identity record ({0})".format(IDENTITY_KEY))
        else:
            add("identity", "ok", "agent_id={0} display_name={1}".format(
                identity.agent_id, identity.display_name))

        if persona is None:
            add("persona", "warn", "no persona record ({0})".format(PERSONA_KEY))
        else:
            add("persona", "ok", "version={0} style={1} language={2}".format(
                persona.version, persona.style, persona.language))

        present = [key for key in STATE_KEYS if disk.checkpoints.get(key) is not None]
        missing_required = [k for k in (IDENTITY_KEY, PERSONA_KEY) if k not in present]
        missing_optional = [k for k in STATE_KEYS
                            if k not in (IDENTITY_KEY, PERSONA_KEY) and k not in present]
        if missing_required:
            add("core_state_keys", "fail", "missing required: {0}".format(
                ", ".join(missing_required)))
        else:
            detail = "required keys present"
            if missing_optional:
                detail += "; empty collections: {0}".format(", ".join(missing_optional))
            add("core_state_keys", "ok", detail)

        runs = state.list_runs()
        stale = [run for run in runs if run.status == "running"]
        if stale:
            sample = ", ".join("{0}(task={1})".format(r.run_id, r.task_id)
                               for r in stale[:5])
            add("stale_runs", "warn",
                "{0} run(s) still marked running: {1}".format(len(stale), sample))
        else:
            add("stale_runs", "ok", "no running run records")
    except Exception as exc:
        add("core_state", "fail", "cannot read core state: {0}".format(exc))
    finally:
        try:
            if state is not None:
                state.close()
        finally:
            try:
                disk.close()
            except Exception:
                pass

    return _emit_doctor(image, checks, args.json)


def _emit_doctor(image: str, checks: List[Dict[str, str]], as_json: bool) -> int:
    failures = [c for c in checks if c["level"] == "fail"]
    warnings = [c for c in checks if c["level"] == "warn"]

    if as_json:
        print(json.dumps({
            "image": image,
            "ok": not failures,
            "checks": checks,
            "failures": len(failures),
            "warnings": len(warnings),
        }, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for check in checks:
            print("[{0}] {1}: {2}".format(check["level"], check["name"], check["detail"]))
        if failures:
            print("doctor: FAIL ({0} fail, {1} warn)".format(len(failures), len(warnings)))
        elif warnings:
            print("doctor: OK with {0} warning(s)".format(len(warnings)))
        else:
            print("doctor: OK")

    return 1 if failures else 0


def cmd_serve(args) -> int:
    print(SERVE_REFUSAL)
    return 2


# --- entry point ------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pyvdisk-agent",
        description="Developer/ops CLI adapter for the Agent Core (Loom).",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    p_init = sub.add_parser("init", help="create an image and initialise identity/persona")
    p_init.add_argument("image", help="path of the image to create")
    p_init.add_argument("--name", required=True, help="display name of the agent")
    p_init.add_argument("--agent-id", default="", help="explicit agent id (default: generated)")
    p_init.add_argument("--size-bytes", type=_positive_int, default=DEFAULT_SIZE_BYTES,
                        help="image size in bytes (default: 64 MiB)")
    p_init.set_defaults(handler=cmd_init)

    p_status = sub.add_parser("status", help="read-only agent status")
    p_status.add_argument("image", help="path of an existing image")
    p_status.add_argument("--json", action="store_true", help="machine-readable output")
    p_status.set_defaults(handler=cmd_status)

    p_doctor = sub.add_parser("doctor", help="read-only health checks")
    p_doctor.add_argument("image", help="path of an existing image")
    p_doctor.add_argument("--json", action="store_true", help="machine-readable output")
    p_doctor.set_defaults(handler=cmd_doctor)

    p_serve = sub.add_parser("serve", help="network adapter (not implemented in this stage)")
    p_serve.add_argument("image", help="path of an existing image")
    p_serve.add_argument("--host", default="127.0.0.1", help="bind host (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8765, help="bind port (default: 8765)")
    p_serve.set_defaults(handler=cmd_serve)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Parse ``argv`` and run one subcommand; returns the process exit code."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse already printed usage/help
        return int(exc.code or 0)
    try:
        return int(args.handler(args))
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception as exc:  # pragma: no cover - defensive last resort
        return _fail("{0}: {1}".format(type(exc).__name__, exc))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
