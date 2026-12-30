"""Tests for the device registry and the local in-process device body."""
from __future__ import annotations

import threading

import pytest

from pyvdisk.core.records import DeviceRecord
from pyvdisk.device.local import CapabilityError, CapabilitySpec, LocalDeviceAgent, LocalResponse
from pyvdisk.device.registry import DEVICES_KEY, DeviceError, DeviceRegistry
from pyvdisk.protocol.envelopes import ResponseEnvelope, make_request


class FakeStore:
    """Checkpoint-shaped store: get(key)/set(key, value), dict-of-dicts values."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.data = {}

    def get(self, key, default=None):
        with self._lock:
            return self.data.get(key, default)

    def set(self, key, value):
        with self._lock:
            self.data[key] = value


def make_record(device_id="dev-1", agent_id="agent-1", caps=None) -> DeviceRecord:
    return DeviceRecord(
        device_id=device_id,
        agent_id=agent_id,
        device_type="laptop",
        platform="linux",
        capabilities=list(caps if caps is not None else ["echo", "read_file"]),
    )


def make_agent(device_id="dev-1", agent_id="agent-1") -> LocalDeviceAgent:
    return LocalDeviceAgent(
        device_id=device_id,
        agent_id=agent_id,
        capabilities=[
            CapabilitySpec(name="echo", handler=lambda payload: {"echo": payload}),
            CapabilitySpec(name="boom", handler=lambda payload: 1 / 0, risk="medium"),
            CapabilitySpec(name="noop", handler=lambda payload: {}),
        ],
        device_type="laptop",
        platform="linux",
    )


# --- registration & lifecycle ------------------------------------------------

def test_register_forces_inactive_and_version_one():
    reg = DeviceRegistry()
    record = make_record()
    record.lifecycle = "active"
    record.version = 7
    stored = reg.register(record)
    assert stored.lifecycle == "inactive"
    assert stored.version == 1
    assert reg.get("dev-1").lifecycle == "inactive"
    assert record.lifecycle == "active"  # caller's record untouched


def test_register_duplicate_raises():
    reg = DeviceRegistry()
    reg.register(make_record())
    with pytest.raises(DeviceError):
        reg.register(make_record())


def test_activate_then_active():
    reg = DeviceRegistry()
    reg.register(make_record())
    assert reg.get("dev-1").lifecycle == "inactive"
    active = reg.activate("dev-1")
    assert active.lifecycle == "active"
    assert active.version == 2
    assert [r.device_id for r in reg.list(lifecycle="active")] == ["dev-1"]
    assert reg.list(lifecycle="inactive") == []


def test_degrade_and_recover():
    reg = DeviceRegistry()
    reg.register(make_record())
    reg.activate("dev-1")
    degraded = reg.degrade("dev-1")
    assert degraded.lifecycle == "degraded"
    recovered = reg.recover("dev-1")
    assert recovered.lifecycle == "active"
    assert recovered.version > degraded.version


def test_illegal_transition_raises_device_error():
    reg = DeviceRegistry()
    reg.register(make_record())
    # inactive -> degraded is not in LIFECYCLE_TRANSITIONS
    with pytest.raises(DeviceError):
        reg.degrade("dev-1")
    # inactive -> recovering is not allowed either
    with pytest.raises(DeviceError):
        reg.recover("dev-1")
    assert reg.get("dev-1").lifecycle == "inactive"
    assert reg.get("dev-1").version == 1


def test_unknown_device_operations_raise():
    reg = DeviceRegistry()
    for op in (reg.activate, reg.deactivate, reg.degrade, reg.recover, reg.heartbeat):
        with pytest.raises(DeviceError):
            op("missing")
    assert reg.get("missing") is None
    assert reg.remove("missing") is False


# --- heartbeat & staleness ---------------------------------------------------

def test_heartbeat_updates_stamp_and_version_only():
    reg = DeviceRegistry()
    reg.register(make_record())
    before = reg.get("dev-1")
    after = reg.heartbeat("dev-1", now_ns=123)
    assert after.last_heartbeat_ns == 123
    assert after.version == before.version + 1
    assert after.lifecycle == before.lifecycle


def test_stale_devices_judgement():
    reg = DeviceRegistry(timeout_ns=1000)
    reg.register(make_record("dev-old"))
    reg.register(make_record("dev-fresh"))
    reg.register(make_record("dev-idle"))
    reg.activate("dev-old")
    reg.activate("dev-fresh")
    reg.heartbeat("dev-old", now_ns=5_000)
    reg.heartbeat("dev-fresh", now_ns=9_500)
    stale = reg.stale_devices(now_ns=10_000)
    assert [r.device_id for r in stale] == ["dev-old"]
    # inactive devices are never stale, even with an ancient heartbeat
    assert "dev-idle" not in [r.device_id for r in stale]
    # exactly timeout_ns of silence is not yet stale (strict >)
    assert [r.device_id for r in reg.stale_devices(now_ns=10_500)] == ["dev-old"]
    assert [r.device_id for r in reg.stale_devices(now_ns=10_501)] == ["dev-old", "dev-fresh"]


def test_heartbeat_does_not_auto_recover_degraded():
    reg = DeviceRegistry()
    reg.register(make_record())
    reg.activate("dev-1")
    reg.degrade("dev-1")
    reg.heartbeat("dev-1", now_ns=42)
    assert reg.get("dev-1").lifecycle == "degraded"


# --- capabilities ------------------------------------------------------------

def test_find_capability_only_active_by_default():
    reg = DeviceRegistry()
    reg.register(make_record("dev-a"))
    reg.register(make_record("dev-b"))
    reg.activate("dev-a")
    assert [r.device_id for r in reg.find_capability("echo")] == ["dev-a"]
    assert reg.find_capability("echo", lifecycle=None) and len(reg.find_capability("echo", lifecycle=None)) == 2
    assert reg.find_capability("echo", lifecycle="inactive")[0].device_id == "dev-b"
    assert reg.find_capability("nope") == []


def test_find_capability_agent_filter_and_set_capabilities():
    reg = DeviceRegistry()
    reg.register(make_record("dev-a", agent_id="agent-1"))
    reg.register(make_record("dev-b", agent_id="agent-2"))
    reg.activate("dev-a")
    reg.activate("dev-b")
    assert [r.device_id for r in reg.find_capability("echo", agent_id="agent-2")] == ["dev-b"]
    updated = reg.set_capabilities("dev-b", ["echo", "echo", "scan"])
    assert updated.capabilities == ["echo", "scan"]
    assert [r.device_id for r in reg.find_capability("scan")] == ["dev-b"]


# --- cursor ------------------------------------------------------------------

def test_cursor_monotonic_and_backwards_raises():
    reg = DeviceRegistry()
    reg.register(make_record("dev-1"))
    assert reg.cursor("dev-1") == 0
    assert reg.advance_cursor("dev-1", 5) == 5
    assert reg.advance_cursor("dev-1", 5) == 5
    assert reg.advance_cursor("dev-1", 9) == 9
    with pytest.raises(DeviceError):
        reg.advance_cursor("dev-1", 8)
    assert reg.cursor("dev-1") == 9


def test_cursor_unknown_device_and_bad_sequence():
    reg = DeviceRegistry()
    reg.register(make_record("dev-1"))
    with pytest.raises(DeviceError):
        reg.cursor("missing")
    with pytest.raises(DeviceError):
        reg.advance_cursor("dev-1", -1)
    with pytest.raises(DeviceError):
        reg.advance_cursor("dev-1", "3")


# --- persistence -------------------------------------------------------------

def test_persistence_reload_keeps_devices():
    store = FakeStore()
    reg = DeviceRegistry(store=store)
    reg.register(make_record("dev-1"))
    reg.activate("dev-1")
    reg.set_capabilities("dev-1", ["echo", "scan"])
    reg.advance_cursor("dev-1", 12)

    assert isinstance(store.data[DEVICES_KEY], dict)
    assert set(store.data[DEVICES_KEY]["dev-1"]) >= {"device_id", "lifecycle", "version"}

    reloaded = DeviceRegistry(store=store)
    record = reloaded.get("dev-1")
    assert record is not None
    assert record.lifecycle == "active"
    assert record.capabilities == ["echo", "scan"]
    assert reloaded.cursor("dev-1") == 12


def test_persistence_remove_deletes_entry():
    store = FakeStore()
    reg = DeviceRegistry(store=store)
    reg.register(make_record("dev-1"))
    assert reg.remove("dev-1") is True
    assert store.data[DEVICES_KEY] == {}
    assert DeviceRegistry(store=store).get("dev-1") is None


def test_corrupt_store_raises_device_error():
    store = FakeStore()
    store.set(DEVICES_KEY, ["not", "a", "dict"])
    with pytest.raises(DeviceError):
        DeviceRegistry(store=store).list()


# --- local agent -------------------------------------------------------------

def test_local_agent_descriptor_and_register():
    agent = make_agent()
    desc = agent.descriptor()
    assert desc.device_id == "dev-1"
    assert desc.agent_id == "agent-1"
    assert desc.device_type == "laptop"
    assert desc.platform == "linux"
    assert desc.lifecycle == "inactive"
    assert desc.capabilities == ["echo", "boom", "noop"]

    reg = DeviceRegistry()
    stored = agent.register(reg)
    assert stored.device_id == "dev-1"
    assert stored.lifecycle == "inactive"
    assert reg.get("dev-1") is not None


def test_capability_names_and_has():
    agent = make_agent()
    assert agent.capability_names() == ["echo", "boom", "noop"]
    assert agent.has("echo") is True
    assert agent.has("nope") is False
    with pytest.raises(CapabilityError):
        agent.capability("nope")


def test_duplicate_capability_rejected():
    spec = CapabilitySpec(name="echo", handler=lambda payload: {})
    with pytest.raises(CapabilityError):
        LocalDeviceAgent("d", "a", [spec, spec])


def test_handle_success():
    agent = make_agent()
    response = agent.handle({"request_id": "req-1", "capability": "echo", "payload": {"x": 1}})
    assert isinstance(response, LocalResponse)
    assert response.status == "completed"
    assert response.output == {"echo": {"x": 1}}
    assert response.error is None
    assert response.device_id == "dev-1"
    assert response.request_id == "req-1"
    assert response.event_seq == 1
    assert "duration_ms" in response.metrics
    as_dict = response.to_dict()
    assert set(as_dict) == {"request_id", "status", "output", "observations", "artifacts",
                            "error", "metrics", "event_seq", "device_id"}


def test_local_handler_accepts_protocol_input_and_preserves_explicit_empty_input():
    agent = make_agent()
    request = make_request("echo", "agent-1", {"x": 1})
    assert agent.handle(request).output == {"echo": {"x": 1}}
    assert agent.handle(request.to_dict()).output == {"echo": {"x": 1}}
    mixed = {"capability": "echo", "input": {}, "payload": {"old": True}}
    assert agent.handle(mixed).output == {"echo": {}}
    response = agent.call(request)
    assert ResponseEnvelope.unwire(response.wire()) == response
    assert response.request_id == request.request_id
    assert response.output == {"echo": {"x": 1}}


@pytest.mark.parametrize("agent_id,device_id,deadline,code", [
    ("elsewhere", "dev-1", None, "agent_mismatch"),
    ("agent-1", "dev-2", None, "device_mismatch"),
    ("agent-1", "dev-1", 1, "deadline_exceeded"),
])
def test_local_transport_rejects_misdirected_or_expired_calls(agent_id, device_id, deadline, code):
    called = []
    agent = LocalDeviceAgent("dev-1", "agent-1", [CapabilitySpec("echo", called.append)])
    request = make_request("echo", agent_id, device_id=device_id, deadline_ns=deadline)
    response = agent.call(request)
    assert response.status == "rejected"
    assert response.error["code"] == code
    assert response.request_id == request.request_id
    assert agent.handle(request.to_dict()).error["code"] == code
    assert not called


def test_handle_unknown_capability_rejected():
    agent = make_agent()
    response = agent.handle({"request_id": "req-2", "capability": "teleport", "payload": {}})
    assert response.status == "rejected"
    assert response.error["code"] == "unknown_capability"
    assert "teleport" in response.error["message"]


def test_handle_missing_capability_field_rejected():
    response = make_agent().handle({"request_id": "req-3", "payload": {}})
    assert response.status == "rejected"
    assert response.error["code"] == "unknown_capability"


def test_handle_handler_error_failed():
    response = make_agent().handle({"request_id": "req-4", "capability": "boom", "payload": {}})
    assert response.status == "failed"
    assert response.error["code"] == "handler_error"
    assert "division by zero" in response.error["message"]
    assert response.output == {}


def test_invoke_direct_and_unknown():
    agent = make_agent()
    assert agent.invoke("echo", {"a": 2}) == {"echo": {"a": 2}}
    assert agent.invoke("noop", {}) == {}
    with pytest.raises(CapabilityError):
        agent.invoke("nope", {})


def test_handle_non_dict_result_rejected_as_body_error():
    agent = LocalDeviceAgent("d", "a", [CapabilitySpec(name="bad", handler=lambda payload: [1, 2])])
    with pytest.raises(CapabilityError):
        agent.handle({"request_id": "r", "capability": "bad", "payload": {}})


def test_end_to_end_registry_plus_agent():
    reg = DeviceRegistry()
    agent = LocalDeviceAgent("dev-9", "agent-9", [
        CapabilitySpec(name="echo", handler=lambda payload: {"echo": payload}),
    ])
    agent.register(reg)
    reg.activate("dev-9")
    targets = reg.find_capability("echo", agent_id="agent-9")
    assert [r.device_id for r in targets] == ["dev-9"]
    response = targets[0] and agent.handle(
        {"request_id": "req-9", "capability": "echo", "payload": {"hello": "world"}})
    assert response.to_dict()["output"] == {"echo": {"hello": "world"}}
    reg.advance_cursor("dev-9", response.event_seq)
    assert reg.cursor("dev-9") == 1
