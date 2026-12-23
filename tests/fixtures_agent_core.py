"""Reusable, dependency-free test doubles for the P5 cross-device fixture.

This module imports nothing from the colleague packages under construction
(``pyvdisk.core.state``, ``pyvdisk.runtime.*``, ``pyvdisk.device.*``,
``pyvdisk.memory.*``, ``pyvdisk.protocol.*``).  The test module imports those
itself and skips a case with ``unittest.SkipTest`` when one is unavailable, so
these doubles stay usable both before and after those modules land.
"""
from __future__ import annotations

import copy

AGENT_ID = "agent.echo"
AGENT_NAME = "Echo"
DESKTOP_ID = "device.desktop.main"
MOBILE_ID = "device.mobile.phone"
FIXED_NS = 1_700_000_000_000_000_000
DESKTOP_REPORT_TEXT = "Q4 报告：收入环比增长 12%，退货率 2.1%。"


# --- checkpoint / disk doubles -------------------------------------------------


class FakeBackend:
    """In-memory stand-in for the pyvdisk checkpoint backend (get / set)."""

    def __init__(self, initial=None):
        self._data = dict(initial or {})
        self.calls = []

    def get(self, key, default=None):
        self.calls.append(("get", key))
        return copy.deepcopy(self._data.get(key, default))

    def set(self, key, value):
        self.calls.append(("set", key))
        self._data[key] = copy.deepcopy(value)
        return True

    def delete(self, key):
        self.calls.append(("delete", key))
        return self._data.pop(key, None) is not None

    def keys(self):
        return list(self._data)

    def snapshot(self):
        return copy.deepcopy(self._data)


class FakeDisk:
    """Minimal DataDisk shape: a checkpoint backend plus mount/close state."""

    def __init__(self, checkpoints=None):
        self.checkpoints = checkpoints if checkpoints is not None else FakeBackend()
        self.mounted = False
        self.mount_count = 0
        self.close_count = 0

    def mount(self):
        self.mounted = True
        self.mount_count += 1
        return self

    def close(self):
        self.mounted = False
        self.close_count += 1

    def __enter__(self):
        return self.mount()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


# --- Core record payloads (Agent Core object model, dict form) ----------------


def make_identity(agent_id=AGENT_ID, name=AGENT_NAME):
    """Dictionary matching pyvdisk.core.records.AgentIdentity."""
    return {
        "schema_version": 1,
        "agent_id": agent_id,
        "continuity_id": "continuity-" + agent_id.replace(".", "-") + "-0001",
        "display_name": name,
        "created_at_ns": FIXED_NS,
        "updated_at_ns": FIXED_NS,
        "version": 1,
        "persona_ref": "/.core/persona.json",
        "source": "agent.core",
    }


def make_persona(agent_id=AGENT_ID):
    """Dictionary matching pyvdisk.core.records.PersonaState."""
    return {
        "schema_version": 1,
        "agent_id": agent_id,
        "version": 1,
        "language": "zh-CN",
        "style": "direct",
        "detail_level": "high",
        "planning_style": "structured",
        "values": ["accuracy", "continuity"],
        "updated_at_ns": FIXED_NS,
        "source_event": "",
    }


def make_device(device_id=DESKTOP_ID, capabilities=("file.read",)):
    """Dictionary matching pyvdisk.core.records.DeviceRecord."""
    if "desktop" in device_id:
        device_type, platform = "desktop", "linux"
    elif "mobile" in device_id:
        device_type, platform = "mobile", "android"
    else:
        device_type, platform = "generic", ""
    return {
        "schema_version": 1,
        "device_id": device_id,
        "agent_id": AGENT_ID,
        "device_type": device_type,
        "platform": platform,
        "lifecycle": "active",
        "capabilities": list(capabilities),
        "sensors": [],
        "actuators": [],
        "last_event_seq": 0,
        "last_heartbeat_ns": FIXED_NS,
        "node_version": "1.0.0",
        "registered_at_ns": FIXED_NS,
        "updated_at_ns": FIXED_NS,
        "version": 1,
        "metadata": {},
    }


def make_task(agent_id, steps, task_id="task-e2e-001",
              goal="读取桌面报告并给出摘要", status="created"):
    """Dictionary matching pyvdisk.core.records.TaskRecord.

    ``steps`` is an iterable of partial dicts; ``step_id`` and dependencies are
    normalised here so each test only states what it cares about.
    """
    normalized = []
    for index, step in enumerate(steps, 1):
        item = dict(step)
        if not item.get("capability"):
            raise ValueError("step %d must name a capability" % index)
        item.setdefault("step_id", "step-%d" % index)
        item.setdefault("target_device", None)
        item.setdefault("status", "pending")
        item.setdefault("depends_on", [])
        item.setdefault("input", {})
        item.setdefault("output_ref", None)
        item.setdefault("run_id", None)
        item.setdefault("attempts", 0)
        item.setdefault("max_retries", 2)
        item.setdefault("timeout_ms", None)
        normalized.append(item)
    return {
        "schema_version": 1,
        "agent_id": agent_id,
        "task_id": task_id,
        "goal": goal,
        "status": status,
        "steps": normalized,
        "checkpoint": None,
        "artifacts": [],
        "priority": 50,
        "created_at_ns": FIXED_NS,
        "updated_at_ns": FIXED_NS,
        "version": 1,
        "source_event": "",
    }


# --- transport doubles ---------------------------------------------------------


def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


class FakeCall:
    """One recorded FakeTransport invocation."""

    def __init__(self, request, capability, device_id):
        self.request = request
        self.capability = capability
        self.device_id = device_id

    def __repr__(self):
        return "FakeCall(capability=%r, device_id=%r)" % (self.capability, self.device_id)


class FakeResponse:
    """Response shape accepted by the dispatcher: attributes plus to_dict()."""

    def __init__(self, request=None, capability="", device_id="", output=None,
                 ok=True, error=None, event_seq=1):
        self.request_id = _get(request, "request_id")
        self.capability = capability
        self.device_id = device_id
        self.task_id = _get(request, "task_id")
        self.step_id = _get(request, "step_id")
        self.run_id = _get(request, "run_id")
        self.agent_id = _get(request, "agent_id")
        self.status = "completed" if ok else "failed"
        self.ok = ok
        self.success = ok
        self.output = dict(output or {})
        self.observations = []
        self.artifacts = []
        self.error = error
        self.event_seq = event_seq

    def to_dict(self):
        return {
            "request_id": self.request_id,
            "capability": self.capability,
            "device_id": self.device_id,
            "task_id": self.task_id,
            "step_id": self.step_id,
            "run_id": self.run_id,
            "status": self.status,
            "output": dict(self.output),
            "error": self.error,
        }


class FakeTransport:
    """Transport double: ``call(request)`` records every request it sees.

    ``outputs`` maps capability name -> output dict.  ``failures`` makes the
    response status ``failed`` without raising; ``exceptions`` raises a chosen
    exception for a capability.  ``response_factory(request, output, ok)``
    overrides the response object (e.g. to return a real ResponseEnvelope).
    """

    def __init__(self, outputs=None, failures=None, exceptions=None,
                 response_factory=None):
        self.outputs = dict(outputs or {})
        self.failures = set(failures or ())
        self.exceptions = dict(exceptions or {})
        self.response_factory = response_factory
        self.calls = []
        self.requests = []
        self.sent = []
        self.connected = True
        self.inbound = []

    # A transport is also a link: RemoteDeviceAgent.connect/send/close use these.
    def connect(self):
        self.connected = True
        return True

    def close(self):
        self.connected = False

    def send(self, envelope):
        # Record on both lanes: ``sent`` for link-level replay assertions and
        # ``requests`` so one list shows all outbound traffic (call + send).
        self.sent.append(envelope)
        self.requests.append(envelope)
        return True

    def recv(self):
        return self.inbound.pop(0) if self.inbound else None

    def call(self, request):
        capability = _get(request, "capability") or _get(request, "action")
        device_id = _get(request, "device_id") or _get(request, "target_device")
        self.calls.append(FakeCall(request, capability, device_id))
        self.requests.append(request)
        if capability in self.exceptions:
            raise self.exceptions[capability]
        ok = capability not in self.failures
        output = copy.deepcopy(self.outputs.get(capability, {"echo": capability}))
        if self.response_factory is not None:
            return self.response_factory(request, output, ok)
        return FakeResponse(request, capability, device_id, output, ok=ok,
                            error=None if ok else "injected failure")

    def count(self, capability=None, device_id=None):
        total = 0
        for entry in self.calls:
            if capability is not None and entry.capability != capability:
                continue
            if device_id is not None and entry.device_id != device_id:
                continue
            total += 1
        return total

    def reset(self):
        self.calls = []
        self.requests = []
        self.sent = []


# --- capability table ----------------------------------------------------------


class CapabilityTable(dict):
    """dict capability-name -> {device_id, handler, output}, plus .calls log."""

    def __init__(self, *args, **kwargs):
        calls = kwargs.pop("calls", None)
        super().__init__(*args, **kwargs)
        self.calls = calls if calls is not None else []


def _handler_payload(args, kwargs):
    if kwargs:
        return dict(kwargs)
    if len(args) == 1:
        value = args[0]
        return dict(value) if isinstance(value, dict) else {"value": value}
    return {"args": list(args)}


def build_capability_table():
    """Desktop file.read returns fixed text; mobile speech.speak logs calls."""
    calls = []

    def file_read(*args, **kwargs):
        return {"text": DESKTOP_REPORT_TEXT}

    def speech_speak(*args, **kwargs):
        payload = _handler_payload(args, kwargs)
        text = payload.get("text") if isinstance(payload, dict) else None
        calls.append({
            "capability": "speech.speak",
            "device_id": MOBILE_ID,
            "text": text if text is not None else payload,
        })
        return {"spoken": text if text is not None else payload}

    table = CapabilityTable(calls=calls)
    table["file.read"] = {
        "device_id": DESKTOP_ID,
        "handler": file_read,
        "output": {"text": DESKTOP_REPORT_TEXT},
    }
    table["speech.speak"] = {
        "device_id": MOBILE_ID,
        "handler": speech_speak,
        "output": {},
    }
    return table


__all__ = [
    "AGENT_ID", "AGENT_NAME", "DESKTOP_ID", "MOBILE_ID", "FIXED_NS",
    "DESKTOP_REPORT_TEXT",
    "FakeBackend", "FakeDisk", "FakeCall", "FakeResponse", "FakeTransport",
    "CapabilityTable", "build_capability_table",
    "make_identity", "make_persona", "make_device", "make_task",
]
