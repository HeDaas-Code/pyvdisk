#!/usr/bin/env python3
"""Embed the Loom Agent Core in a host application, end to end.

This example is the smallest honest embedding story:

    create image -> open core -> register a device body -> create a task ->
    dispatch it over a local transport -> write memory -> compile the prompt
    context -> append/verify events -> close -> reopen the same image and prove
    identity, task, device, memory and events survived.

Stdlib only, no network, no sleeps, no daemon, no background thread.  Run from
the repository root:

    python examples/embed_agent_core.py

Exit code 0 and a final ``EMBED DEMO: PASS`` line on success; any failure prints
``EMBED DEMO: FAIL -- ...`` and exits 1.
"""
from __future__ import annotations

import os
import sys
import tempfile
import traceback

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pyvdisk.agent import AgentCore, AgentCoreConfig  # noqa: E402

IMAGE_NAME = "loom-embed.vdisk"
IMAGE_SIZE = 8 * 1024 * 1024
DEVICE_ID = "device.desktop.main"
GOAL = "read the quarterly report"


def ok(message: str) -> None:
    print("[ok] {0}".format(message))


def skip(message: str) -> None:
    print("[skip: {0}]".format(message))


# --- local transport ---------------------------------------------------------


class _Response:
    """The response shape the dispatcher understands (attributes or keys)."""

    def __init__(self, request_id, status="completed", output=None,
                 artifacts=None, error=None, event_seq=1):
        self.request_id = request_id
        self.status = status
        self.output = dict(output or {})
        self.artifacts = list(artifacts or [])
        self.error = error
        self.event_seq = event_seq

    @property
    def ok(self):
        return self.status == "completed"


class _Transport:
    """A local stand-in for a real device transport: one request in, one out."""

    def __init__(self):
        self.requests = []

    def call(self, request):
        self.requests.append(request)
        capability = getattr(request, "capability", "")
        if capability == "file.read":
            return _Response(
                getattr(request, "request_id", ""),
                status="completed",
                output={"chars": 42, "path": "reports/q4.md"},
                artifacts=["mem://reports/q4.md"],
                event_seq=1,
            )
        return _Response(getattr(request, "request_id", ""), status="failed",
                         error={"code": "unsupported", "message": capability})


# --- demo --------------------------------------------------------------------


def _step_output_ref(task):
    """First settled step's output_ref (task.artifacts only fills via snapshots)."""
    for step in task.steps:
        if step.output_ref:
            return step.output_ref
    return None


def run_demo() -> None:
    config = AgentCoreConfig(display_name="Loom Embed Demo", size_bytes=IMAGE_SIZE)

    with tempfile.TemporaryDirectory(prefix="loom-embed-") as tmp:
        path = os.path.join(tmp, IMAGE_NAME)

        # --- act 1: create the image and open the core -----------------------
        core = AgentCore.create(path, config)
        agent_id = core.identity.agent_id
        continuity_id = core.identity.continuity_id
        ok("core created: agent_id={0} continuity_id={1}".format(agent_id, continuity_id))

        try:
            # --- act 2: register the device body and activate it -------------
            device = core.devices.register(
                DEVICE_ID,
                device_type="desktop",
                platform="linux",
                capabilities=["file.read"],
                activate=True,
            )
            assert device.lifecycle == "active", device.lifecycle
            assert device.agent_id == agent_id, device.agent_id
            hits = core.devices.find_capability("file.read")
            if hits:
                ok("device active: device_id={0} lifecycle={1} capabilities={2}".format(
                    device.device_id, device.lifecycle, ",".join(device.capabilities)))
            else:
                skip("capability index returned no device for file.read")

            # --- act 3: create a two-step task -------------------------------
            task = core.tasks.create(
                GOAL,
                [
                    {"step_id": "read", "capability": "file.read",
                     "target_device": DEVICE_ID,
                     "input": {"path": "reports/q4.md"}},
                    {"step_id": "summarize", "capability": "file.read",
                     "target_device": DEVICE_ID,
                     "input": {"path": "reports/q4.summary.md"}},
                ],
                priority=70,
            )
            task_id = task.task_id
            assert task.status == "created", task.status
            ok("task created: task_id={0} status={1} steps={2}".format(
                task_id, task.status, ",".join(s.step_id for s in task.steps)))

            # --- act 4: dispatch over the local transport --------------------
            transport = _Transport()
            result = core.tasks.run(task_id, transport=transport)
            assert result.status == "completed", result.status
            assert result.steps_executed == 2, result.steps_executed
            assert len(transport.requests) == 2, len(transport.requests)
            assert transport.requests[0].capability == "file.read"
            settled = core.tasks.get(task_id)
            assert settled.status == "completed", settled.status
            assert _step_output_ref(settled) is not None, "no step output_ref"
            ok("task dispatched: status={0} steps_executed={1} runs={2} step_output_ref={3}".format(
                result.status, result.steps_executed, len(result.runs),
                _step_output_ref(settled)))

            # --- act 5: durable memory --------------------------------------
            memory = core.memory.remember(
                "user", "prefers", "compact_tables", "用户偏好紧凑表格",
                type_="preference", source_device=DEVICE_ID,
            )
            recalled = core.memory.recall("紧凑", limit=5)
            assert [m.memory_id for m in recalled] == [memory.memory_id], recalled
            ok("memory written: memory_id={0} type={1} recall_hits={2}".format(
                memory.memory_id, memory.type, len(recalled)))

            # --- act 6: compile the prompt-facing context -------------------
            context = core.context.compile(
                device_id=DEVICE_ID, task_id=task_id, query="紧凑",
                memory_limit=8, event_limit=5,
            )
            block = context.to_prompt_block()
            assert context.agent_id == agent_id, context.agent_id
            assert context.device_id == DEVICE_ID, context.device_id
            assert block.strip(), "empty prompt block"
            assert "compact_tables" in "".join(
                str(m.get("object", "")) for m in context.memories)
            ok("context compiled: context_version={0} token_estimate={1} memories={2}".format(
                context.context_version, context.token_estimate(), len(context.memories)))
            print("--- prompt block begin ---")
            print(block.rstrip("\n"))
            print("--- prompt block end ---")

            # --- act 7: append-only events ----------------------------------
            first = core.events.append("/agent/demo", "agent.demo.started", {"v": 1})
            second = core.events.append("/agent/demo", "agent.demo.ready", {"v": 2})
            assert getattr(first, "sequence") < getattr(second, "sequence")
            assert core.events.verify("/agent/demo") is True
            ok("events appended: topic=/agent/demo count={0} last_seq={1} verify=True".format(
                core.events.count("/agent/demo"), core.events.last_seq("/agent/demo")))
        finally:
            core.close()

        assert core.closed is True

        # --- act 8: reopen the same image and prove state survived ----------
        with AgentCore.open(path, config=config) as reopened:
            assert reopened.identity.agent_id == agent_id, reopened.identity.agent_id
            assert reopened.identity.continuity_id == continuity_id
            stored_task = reopened.tasks.get(task_id)
            assert stored_task.status == "completed", stored_task.status
            assert [d.device_id for d in reopened.devices.list()] == [DEVICE_ID]
            memories = reopened.memory.list()
            assert len(memories) == 1, len(memories)
            assert memories[0].memory_id == memory.memory_id
            assert reopened.events.verify("/agent/demo") is True
            assert reopened.events.count("/agent/demo") >= 2
            ok("reopened image: agent_id={0} task={1}/{2} devices={3} memories={4} events={5}".format(
                reopened.identity.agent_id, stored_task.task_id, stored_task.status,
                len(reopened.devices.list()), len(memories),
                reopened.events.count("/agent/demo")))

        # --- act 9: temp dir is gone after the context manager -------------
        if not os.path.exists(path):
            ok("cleanup: temporary directory removed ({0})".format(tmp))
        else:
            skip("temporary image still present at {0}".format(path))


def main() -> int:
    try:
        run_demo()
    except Exception as exc:  # noqa: BLE001 - demo must report, not crash opaquely
        traceback.print_exc()
        print("EMBED DEMO: FAIL -- {0}: {1}".format(type(exc).__name__, exc))
        return 1
    print("EMBED DEMO: PASS")
    return 0


if __name__ == "__main__":
    # A redirected Windows console may use a code page without Chinese.
    # Keep the caller's encoding and escape only unrepresentable characters.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
