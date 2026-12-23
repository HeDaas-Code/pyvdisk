#!/usr/bin/env python3
"""PyVDisk Agent Core demo: six acts, one file, standard library only.

    python examples/agent_core_demo.py

No network, no sleeps, no optional dependency. Everything printed below is a
fact read back off a real object from ``pyvdisk.core.records`` or a real error
list from ``pyvdisk.core.schema`` -- nothing is narrated.

The six acts map onto the team task tree (``docs/TEAM_TASK_TREE.md``):

    Act 1  AgentIdentity ................ measures  P0.1  (frozen schema)
    Act 2  PersonaState.bump ............ measures  P0.1 + P4 (persona continuity)
    Act 3  DeviceRecord / registry ...... measures  P3    (device lifecycle)
    Act 4  TaskRecord graph ............. measures  P2    (Task/Step dependencies)
    Act 5  MemoryRecord supersede ....... measures  P4    (memory versioning)
    Act 6  validate_named ............... measures  P0.1  (machine-checkable schema)

Act 3 upgrades itself when ``pyvdisk.device.registry`` lands: the module is
imported optionally, and the act degrades to a plain ``DeviceRecord`` transition
walk (still asserting the lifecycle table) when it is not there yet.

Exit code 0 and a final ``AGENT CORE DEMO: PASS`` line mean every assertion in
every act held. Any failed assertion prints ``AGENT CORE DEMO: FAIL -- <why>``
and exits 1.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
from dataclasses import replace

# Run straight from a checkout: `python examples/agent_core_demo.py` puts
# examples/ on sys.path, not the repository root.  If pyvdisk is not installed,
# add the root -- same trick as examples/quickstart.py.
if importlib.util.find_spec("pyvdisk") is None:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pyvdisk.core.records import (  # noqa: E402 - path fix above must run first
    AgentIdentity,
    DeviceRecord,
    MemoryRecord,
    PersonaState,
    SchemaError,
    TaskRecord,
    TaskStep,
)
from pyvdisk.core.schema import validate_named  # noqa: E402


# --- harness -----------------------------------------------------------------


class DemoFailure(AssertionError):
    """A check that had to hold did not hold."""


def _optional(path_attr):
    """Import a module that may still be under construction; None if absent."""
    try:
        module = __import__(path_attr, fromlist=["*"])
        return module
    except Exception:
        return None


def _expect(condition, message):
    if not condition:
        raise DemoFailure(message)


def _header(index, title):
    print("\n=== act {0}/6 · {1} ===".format(index, title))


def _device(agent_id, device_id, device_type, platform, capabilities):
    return DeviceRecord(
        device_id=device_id,
        agent_id=agent_id,
        device_type=device_type,
        platform=platform,
        capabilities=list(capabilities),
        metadata={"node_version": "1.0.0", "demo": True},
    ).validate()


# --- act 1: identity ---------------------------------------------------------


def act_identity(workdir):
    _header(1, "身份 · AgentIdentity (P0.1)")
    ident = AgentIdentity.create(display_name="Echo Demo", agent_id="agent.demo01")
    ident.validate()
    print("agent_id       = {0}".format(ident.agent_id))
    print("continuity_id  = {0}".format(ident.continuity_id))
    print("version        = {0}".format(ident.version))
    print("schema_version = {0}".format(ident.schema_version))
    print("persona_ref    = {0}".format(ident.persona_ref))

    path = os.path.join(workdir, "identity.json")
    payload = ident.to_dict()
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
    with open(path, "r", encoding="utf-8") as fh:
        loaded = json.load(fh)

    restored = AgentIdentity.from_dict(loaded)
    _expect(restored.agent_id == ident.agent_id, "agent_id changed across the JSON round-trip")
    _expect(restored.continuity_id == ident.continuity_id, "continuity_id changed across reload")
    _expect(restored.version == ident.version, "version changed across reload")
    _expect(restored.to_dict() == ident.to_dict(), "record body differs after reload")
    _expect(restored.created_at_ns == ident.created_at_ns, "created_at_ns not preserved")

    errors = validate_named("agent_identity", loaded)
    _expect(errors == [], "identity failed its own schema: {0}".format(errors))
    print("round-trip     = {0} bytes on disk, 0 schema errors, "
          "agent_id/continuity_id/version identical".format(os.path.getsize(path)))
    print("[ok] identity survives serialize -> file -> deserialize unchanged")
    return ident


# --- act 2: persona ----------------------------------------------------------


def act_persona(agent_id):
    _header(2, "人格与版本 · PersonaState.bump (P0.1 / P4)")
    v1 = PersonaState(agent_id=agent_id, detail_level="high").validate()
    v2 = v1.bump("demo.persona.tune", detail_level="medium")

    print("v1: detail_level={0} style={1} version={2}".format(
        v1.detail_level, v1.style, v1.version))
    print("v2: detail_level={0} style={1} version={2} source_event={3}".format(
        v2.detail_level, v2.style, v2.version, v2.source_event))

    _expect(v1.version == 1, "first persona version is not 1")
    _expect(v2.version == 2, "bump() did not produce version 2")
    _expect(v1.detail_level == "high", "bump() mutated the previous persona in place")
    _expect(v2.detail_level == "medium", "bump() did not apply the new detail_level")
    _expect(v2.agent_id == agent_id, "bump() dropped agent_id")
    _expect(v2.updated_at_ns >= v1.updated_at_ns, "bump() went backwards in time")
    _expect(validate_named("persona_state", v2.to_dict()) == [],
            "persona v2 failed schema validation")
    print("version 1 -> 2, previous state untouched, detail_level high -> medium")
    print("[ok] persona edits are append-only and versioned")
    return v2


# --- act 3: devices ----------------------------------------------------------


def act_devices(agent_id):
    _header(3, "设备注册 · lifecycle (P3)")

    registry_mod = _optional("pyvdisk.device.registry")
    registry_cls = getattr(registry_mod, "DeviceRegistry", None) if registry_mod else None

    if registry_cls is not None:
        registry = registry_cls()
        desktop = _device(agent_id, "device.desktop.main", "desktop", "linux-x86_64",
                          ["file.read", "screen.read", "browser.open", "terminal.run"])
        mobile = _device(agent_id, "device.mobile.phone", "mobile", "android-14",
                         ["notification.read", "screen.read"])
        for record in (desktop, mobile):
            registry.register(record)
        activated = [registry.activate(device_id)
                     for device_id in ("device.desktop.main", "device.mobile.phone")]
        for record in registry.list():
            print("{0:<20} type={1:<8} lifecycle={2:<8} version={3} capabilities={4}".format(
                record.device_id, record.device_type, record.lifecycle,
                record.version, ",".join(record.capabilities)))

        listed = registry.list(agent_id=agent_id)
        _expect(len(listed) == 2, "registry holds {0} devices, expected 2".format(len(listed)))
        _expect(all(rec.lifecycle == "active" for rec in listed), "a device is not active")
        _expect(all(rec.version == 2 for rec in activated), "activate() did not bump version")
        _expect([rec.device_id for rec in listed] == ["device.desktop.main", "device.mobile.phone"],
                "registered device ids differ from the requested set")
        _expect(sorted(listed[0].capabilities) == sorted(desktop.capabilities),
                "desktop capabilities were not preserved through the registry")
        print("2 devices registered (inactive, v1) and activated (v2); capabilities preserved")
        print("[ok] DeviceRegistry register -> activate round-trip verified")
        return

    print("[skip: pyvdisk.device.registry 不可用 — P3 并行开发中，改用 DeviceRecord 转换演示]")
    desktop = _device(agent_id, "device.desktop.main", "desktop", "linux-x86_64",
                      ["file.read", "screen.read", "browser.open", "terminal.run"])
    mobile = _device(agent_id, "device.mobile.phone", "mobile", "android-14",
                     ["notification.read", "screen.read"])
    for record in (desktop, mobile):
        print("{0:<20} type={1:<8} lifecycle={2:<8} capabilities={3}".format(
            record.device_id, record.device_type, record.lifecycle,
            ",".join(record.capabilities)))

    inactive = desktop.transition("inactive")
    active = inactive.transition("active")
    print("device.desktop.main: {0} -> {1} -> {2} (version {3} -> {4})".format(
        desktop.lifecycle, inactive.lifecycle, active.lifecycle,
        desktop.version, active.version))
    _expect(active.lifecycle == "active", "desktop did not reach active")
    _expect(active.version == 3, "lifecycle transitions did not bump version")
    _expect("file.read" in active.capabilities, "desktop lost its file.read capability")
    _expect(not active.can_transition("unconfigured"),
            "active -> unconfigured should be illegal per LIFECYCLE_TRANSITIONS")

    try:
        active.transition("unconfigured")
    except SchemaError as exc:
        print("illegal transition rejected: {0}".format(exc))
    else:
        raise DemoFailure("active -> unconfigured was accepted")
    print("[ok] DeviceRecord transitions verified (fallback path, 2 devices, 1 illegal move rejected)")


# --- act 4: task graph -------------------------------------------------------


def act_task(agent_id):
    _header(4, "任务图 · TaskRecord / TaskStep (P2)")
    steps = [
        TaskStep(step_id="step-1", capability="file.read",
                 target_device="device.desktop.main",
                 input={"path": "/reports/weekly.md"}),
        TaskStep(step_id="step-2", capability="file.read",
                 target_device="device.desktop.main",
                 depends_on=["step-1"], input={"path": "/reports/appendix.md"}),
        TaskStep(step_id="step-3", capability="artifact.create",
                 target_device="device.desktop.main",
                 depends_on=["step-2"], input={"name": "summary.md"}),
    ]
    task = TaskRecord(agent_id=agent_id, goal="读取桌面报告并生成摘要", steps=steps).validate()
    task = task.transition("planned").transition("running", "demo.task.start")
    print("goal={0} status={1}".format(task.goal, task.status))
    print("step graph: {0}".format(" -> ".join(
        "{0}[{1}]{2}".format(s.step_id, s.capability,
                             " after " + ",".join(s.depends_on) if s.depends_on else "")
        for s in task.steps)))

    ready = [s.step_id for s in task.ready_steps()]
    print("ready_steps() = {0}".format(ready))
    _expect(ready == ["step-1"], "only step-1 should be ready at t0, got {0}".format(ready))

    for step_id in ("step-1", "step-2", "step-3"):
        current = task.step(step_id)
        _expect(step_id in [s.step_id for s in task.ready_steps()],
                "{0} was not ready when its turn came".format(step_id))
        task = task.with_step(replace(current, status="succeeded",
                                      output_ref="core://tasks/{0}/{1}".format(task.task_id, step_id)))
        print("{0} -> succeeded, ready_steps() = {1}".format(
            step_id, [s.step_id for s in task.ready_steps()]))

    task = task.transition("completed", "demo.task.done")
    print("final: status={0} version={1} steps={2}".format(
        task.status, task.version,
        ",".join("{0}:{1}".format(s.step_id, s.status) for s in task.steps)))

    _expect(task.status == "completed", "task did not reach completed")
    _expect(all(s.status == "succeeded" for s in task.steps), "a step was left unfinished")
    _expect(task.ready_steps() == [], "steps still ready after completion")
    _expect(validate_named("task_record", task.to_dict()) == [], "task failed schema validation")
    print("[ok] 3-step dependency graph drained in order, task completed (version {0})".format(
        task.version))
    return task


# --- act 5: memory -----------------------------------------------------------


def act_memory(agent_id):
    _header(5, "记忆 · MemoryRecord / supersede (P4)")
    first = MemoryRecord(
        agent_id=agent_id,
        type="preference",
        subject="user",
        predicate="prefers",
        object="compact_tables",
        content="用户偏好紧凑表格。",
        source_event="evt-100",
        source_device="device.mobile.phone",
    ).validate()

    second = replace(
        first,
        memory_id="mem-" + "demo0002",
        content="用户偏好紧凑表格，并附一行摘要。",
        source_event="evt-118",
        source_device="device.desktop.main",
        version=first.version + 1,
        supersedes=first.memory_id,
    ).validate()
    first = replace(first, superseded_by=second.memory_id,
                    valid_to_ns=second.valid_from_ns).validate()

    print("v1: memory_id={0} version={1} superseded_by={2} active={3}".format(
        first.memory_id, first.version, first.superseded_by, first.active))
    print("v2: memory_id={0} version={1} supersedes={2} active={3}".format(
        second.memory_id, second.version, second.supersedes, second.active))
    print("key v1={0}  key v2={1}".format(first.key(), second.key()))

    _expect(first.active is False, "superseded record still reports active")
    _expect(second.active is True, "replacement record is not active")
    _expect(first.superseded_by == second.memory_id, "forward pointer missing on v1")
    _expect(second.supersedes == first.memory_id, "backward pointer missing on v2")
    _expect(second.version == first.version + 1, "version did not increase on supersede")
    _expect(first.key() == second.key(), "supersede changed the subject|predicate|object key")
    _expect(validate_named("memory_record", first.to_dict()) == [], "v1 failed schema")
    _expect(validate_named("memory_record", second.to_dict()) == [], "v2 failed schema")
    print("[ok] supersede keeps one live record and one closed record, same key, version+1")
    return first, second


# --- act 6: schema -----------------------------------------------------------


def act_schema(agent_id):
    _header(6, "Schema 校验 · validate_named (P0.1)")
    illegal = {
        "schema_version": 1,
        "agent_id": agent_id,
        "memory_id": "mem-illegal01",
        "type": "preference",
        "predicate": "prefers",
        "object": "compact_tables",
        "content": "这条记录刻意缺少 subject 字段。",
        "confidence": 1.0,
    }
    errors = validate_named("memory_record", illegal)
    print("illegal payload (no subject) -> {0} error(s):".format(len(errors)))
    for line in errors:
        print("  - {0}".format(line))
    _expect(len(errors) > 0, "an illegal payload validated clean")
    _expect(any("$.subject" in line for line in errors),
            "missing subject was not reported at $.subject: {0}".format(errors))

    legal = MemoryRecord(
        agent_id=agent_id,
        type="semantic",
        subject="report",
        predicate="located_at",
        object="/reports/weekly.md",
        content="周报位于桌面 /reports/weekly.md。",
        source_event="evt-121",
        source_device="device.desktop.main",
    ).validate().to_dict()
    ok = validate_named("memory_record", legal)
    print("legal payload -> {0}".format(ok))
    _expect(ok == [], "a valid record produced errors: {0}".format(ok))
    print("[ok] schema rejects the broken payload at $.subject and accepts the fixed one")
    return errors, ok


# --- main --------------------------------------------------------------------


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    print("PyVDisk Agent Core demo · 6 acts · stdlib only · no network")
    print("records: pyvdisk.core.records  schema: pyvdisk.core.schema")
    print("registry: {0}".format(
        "available" if _optional("pyvdisk.device.registry") is not None else "not present (P3 in progress)"))

    workdir = tempfile.mkdtemp(prefix="agent-core-demo-")
    status = 1
    try:
        ident = act_identity(workdir)
        act_persona(ident.agent_id)
        act_devices(ident.agent_id)
        act_task(ident.agent_id)
        act_memory(ident.agent_id)
        act_schema(ident.agent_id)
    except DemoFailure as exc:
        print("\nAGENT CORE DEMO: FAIL -- {0}".format(exc))
        return 1
    except SchemaError as exc:
        print("\nAGENT CORE DEMO: FAIL -- a generated object was rejected: {0}".format(exc))
        return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print("\nAGENT CORE DEMO: PASS")
    status = 0
    return status


if __name__ == "__main__":
    sys.exit(main())
