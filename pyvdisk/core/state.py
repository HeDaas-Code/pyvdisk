"""Durable ``CoreState``: the persisted projection of the Agent Core object model.

The kernel keeps exactly one JSON-compatible document per namespace inside the
data disk checkpoint store, so a Core can be reconstructed on any device body
without scanning the whole filesystem. Version numbers are the only
concurrency primitive: a writer reads a version, writes ``version + 1``, and a
stale write is rejected rather than silently overwriting newer state.

Stdlib only. All serialization goes through ``records.CoreObject.to_dict`` /
``records.CoreObject.from_dict`` so unknown fields are contract violations.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from .records import (
    SCHEMA_VERSION,
    AgentIdentity,
    DeviceRecord,
    IntentState,
    PersonaState,
    RunAttempt,
    TaskRecord,
)

IDENTITY_KEY = "__core_identity__"
PERSONA_KEY = "__core_persona__"
INTENT_KEY = "__core_intent__"
DEVICES_KEY = "__core_devices__"
TASKS_KEY = "__core_tasks__"
RUNS_KEY = "__core_runs__"

STATE_KEYS = (IDENTITY_KEY, PERSONA_KEY, INTENT_KEY, DEVICES_KEY, TASKS_KEY, RUNS_KEY)


class CoreStateError(RuntimeError):
    """Raised when CoreState cannot honour a persistence request."""


def _now_ns() -> int:
    return time.time_ns()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class CoreState:
    """Versioned, crash-safe persistence for every Core object.

    ``disk`` is a ``pyvdisk.DataDisk``; it may already be mounted or still
    unmounted. Reads and writes lazily mount it on first use.
    """

    PROTECTED_ROOTS = ("/.core", "/.memory", "/.tasks", "/.events", "/.system")

    def __init__(self, disk=None, *, backend=None):
        if disk is None and backend is None:
            raise CoreStateError("disk is required")
        if disk is not None and backend is not None:
            raise CoreStateError("pass either disk or backend, not both")
        self.disk = disk
        self._injected_backend = backend
        self._checkpoints = None
        self._versions: Dict[str, int] = {}
        self._mounted = False
        self._owns_mount = False
        self._closed = False
        if backend is not None:
            for name in ("get", "set"):
                if not callable(getattr(backend, name, None)):
                    raise CoreStateError(
                        "backend must expose {0}(...)".format(name))
            self._checkpoints = backend
            self._mounted = True
        else:
            store = getattr(disk, "checkpoints", None)
            if store is not None:
                self._checkpoints = store
                self._mounted = True

    # --- lifecycle -----------------------------------------------------------

    def mount(self) -> "CoreState":
        if self._checkpoints is None:
            if self._injected_backend is not None:
                self._checkpoints = self._injected_backend
            elif not getattr(self.disk, "mounted", True):
                self.disk.mount()
                self._owns_mount = True
            if self._injected_backend is None:
                store = getattr(self.disk, "checkpoints", None)
                if store is None:
                    raise CoreStateError("data disk exposes no checkpoint store after mount")
                self._checkpoints = store
        self._mounted = True
        self._closed = False
        return self

    def close(self) -> None:
        # Sticky latch: once closed, this instance refuses further storage
        # access instead of silently re-mounting underneath the caller.
        self._closed = True
        if not self._mounted:
            return
        self._mounted = False
        self._checkpoints = None
        self._versions.clear()
        if self._owns_mount:
            self._owns_mount = False
            if self.disk is not None and getattr(self.disk, "mounted", False):
                self.disk.close()

    @classmethod
    def from_backend(cls, backend) -> "CoreState":
        """Build a CoreState over any get/set backend (no DataDisk required)."""
        return cls(None, backend=backend)

    @property
    def mounted(self) -> bool:
        return self._mounted

    def __enter__(self) -> "CoreState":
        return self.mount()

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    # --- storage primitives --------------------------------------------------

    def _store(self):
        if self._checkpoints is None:
            if self._closed:
                raise CoreStateError(
                    "core state is closed; create a new CoreState to reopen the image")
            self.mount()
        return self._checkpoints

    def _stored_version(self, storage_key: str) -> Optional[int]:
        payload = self._store().get(storage_key, None)
        version = payload.get("version") if isinstance(payload, dict) else None
        if _is_int(version):
            return version
        return self._versions.get(storage_key)

    def _put_single(self, storage_key: str, obj, increment: bool = False):
        obj.validate()
        stored = self._stored_version(storage_key)
        if stored is not None and obj.version < stored:
            raise CoreStateError("stale version")
        payload = obj.to_dict()
        if increment and stored is not None:
            payload["version"] = max(obj.version, stored) + 1
        payload["updated_at_ns"] = _now_ns()
        self._store().set(storage_key, payload)
        self._versions[storage_key] = payload["version"]
        return type(obj).from_dict(payload)

    def _get_single(self, storage_key: str, cls):
        payload = self._store().get(storage_key, None)
        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise CoreStateError("corrupt record at {0}".format(storage_key))
        record = cls.from_dict(payload)
        record.validate()
        self._versions[storage_key] = record.version
        return record

    def _load_items(self, storage_key: str) -> Dict[str, Any]:
        payload = self._store().get(storage_key, None)
        if payload is None:
            return {}
        if not isinstance(payload, dict):
            raise CoreStateError("corrupt collection at {0}".format(storage_key))
        items = payload.get("items", {})
        if not isinstance(items, dict):
            raise CoreStateError("corrupt collection at {0}".format(storage_key))
        return items

    def _write_items(self, storage_key: str, items: Dict[str, Any]) -> None:
        self._store().set(storage_key, {"schema_version": SCHEMA_VERSION, "items": items})

    def _put_record(self, storage_key: str, record_id: str, obj):
        if not isinstance(record_id, str) or record_id.strip() == "":
            raise CoreStateError("record id must be a non-empty string")
        obj.validate()
        items = self._load_items(storage_key)
        existing = items.get(record_id)
        stored = existing.get("version") if isinstance(existing, dict) else None
        if _is_int(stored) and obj.version < stored:
            raise CoreStateError("stale version")
        payload = obj.to_dict()
        payload["updated_at_ns"] = _now_ns()
        items[record_id] = payload
        self._write_items(storage_key, items)
        self._versions["{0}#{1}".format(storage_key, record_id)] = payload["version"]
        return type(obj).from_dict(payload)

    def _record(self, storage_key: str, record_id: str, cls):
        items = self._load_items(storage_key)
        payload = items.get(record_id)
        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise CoreStateError("corrupt record {0} in {1}".format(record_id, storage_key))
        record = cls.from_dict(payload)
        record.validate()
        return record

    # --- identity ------------------------------------------------------------

    def load_identity(self) -> Optional[AgentIdentity]:
        return self._get_single(IDENTITY_KEY, AgentIdentity)

    def save_identity(self, identity: AgentIdentity) -> AgentIdentity:
        if not isinstance(identity, AgentIdentity):
            raise CoreStateError("save_identity expects an AgentIdentity")
        return self._put_single(IDENTITY_KEY, identity, increment=True)

    def init_identity(self, display_name: str, **kw) -> AgentIdentity:
        return self.save_identity(AgentIdentity.create(display_name, **kw))

    # --- persona -------------------------------------------------------------

    def load_persona(self) -> Optional[PersonaState]:
        return self._get_single(PERSONA_KEY, PersonaState)

    def save_persona(self, persona: PersonaState) -> PersonaState:
        if not isinstance(persona, PersonaState):
            raise CoreStateError("save_persona expects a PersonaState")
        return self._put_single(PERSONA_KEY, persona)

    def update_persona(self, source_event: str, **changes) -> PersonaState:
        current = self.load_persona()
        if current is None:
            identity = self.load_identity()
            if identity is None:
                raise CoreStateError("cannot update persona before identity exists")
            current = PersonaState(agent_id=identity.agent_id)
        return self.save_persona(current.bump(source_event, **changes))

    # --- intent --------------------------------------------------------------

    def load_intent(self) -> Optional[IntentState]:
        return self._get_single(INTENT_KEY, IntentState)

    def save_intent(self, intent: IntentState) -> IntentState:
        if not isinstance(intent, IntentState):
            raise CoreStateError("save_intent expects an IntentState")
        return self._put_single(INTENT_KEY, intent)

    # --- devices -------------------------------------------------------------

    def list_devices(self) -> List[DeviceRecord]:
        items = self._load_items(DEVICES_KEY)
        records = [DeviceRecord.from_dict(v) for v in items.values() if isinstance(v, dict)]
        records.sort(key=lambda r: r.device_id)
        return records

    def get_device(self, device_id: str) -> Optional[DeviceRecord]:
        return self._record(DEVICES_KEY, device_id, DeviceRecord)

    def save_device(self, record: DeviceRecord) -> DeviceRecord:
        if not isinstance(record, DeviceRecord):
            raise CoreStateError("save_device expects a DeviceRecord")
        return self._put_record(DEVICES_KEY, record.device_id, record)

    def remove_device(self, device_id: str) -> bool:
        items = self._load_items(DEVICES_KEY)
        if device_id not in items:
            return False
        del items[device_id]
        self._write_items(DEVICES_KEY, items)
        self._versions.pop("{0}#{1}".format(DEVICES_KEY, device_id), None)
        return True

    # --- tasks / runs --------------------------------------------------------

    def list_tasks(self, status: Optional[str] = None) -> List[TaskRecord]:
        items = self._load_items(TASKS_KEY)
        tasks = [TaskRecord.from_dict(v) for v in items.values() if isinstance(v, dict)]
        if status is not None:
            tasks = [t for t in tasks if t.status == status]
        tasks.sort(key=lambda t: (t.created_at_ns, t.task_id))
        return tasks

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        return self._record(TASKS_KEY, task_id, TaskRecord)

    def save_task(self, task: TaskRecord) -> TaskRecord:
        if not isinstance(task, TaskRecord):
            raise CoreStateError("save_task expects a TaskRecord")
        task.validate()
        return self._put_record(TASKS_KEY, task.task_id, task)

    def save_run(self, run: RunAttempt) -> RunAttempt:
        if not isinstance(run, RunAttempt):
            raise CoreStateError("save_run expects a RunAttempt")
        return self._put_record(RUNS_KEY, run.run_id, run)

    def get_run(self, run_id: str) -> Optional[RunAttempt]:
        return self._record(RUNS_KEY, run_id, RunAttempt)

    def list_runs(self, task_id: Optional[str] = None) -> List[RunAttempt]:
        items = self._load_items(RUNS_KEY)
        runs = [RunAttempt.from_dict(v) for v in items.values() if isinstance(v, dict)]
        if task_id is not None:
            runs = [r for r in runs if r.task_id == task_id]
        runs.sort(key=lambda r: (r.created_at_ns, r.run_id))
        return runs

    # --- generic -------------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        identity = self.load_identity()
        persona = self.load_persona()
        intent = self.load_intent()
        return {
            "mounted": self._mounted,
            "identity": identity.to_dict() if identity is not None else None,
            "persona": persona.to_dict() if persona is not None else None,
            "intent": intent.to_dict() if intent is not None else None,
            "devices": [d.to_dict() for d in self.list_devices()],
            "tasks": [t.to_dict() for t in self.list_tasks()],
            "runs": [r.to_dict() for r in self.list_runs()],
            "versions": dict(self._versions),
        }

    def raw_get(self, key: str) -> Optional[Dict[str, Any]]:
        """Read one raw checkpoint entry outside the protected core namespace."""
        if not isinstance(key, str) or key.strip() == "":
            raise CoreStateError("raw_get needs a non-empty key")
        if self._is_protected(key):
            raise CoreStateError("protected namespace: {0}".format(key))
        value = self._store().get(key, None)
        return value if isinstance(value, dict) else None

    @classmethod
    def _is_protected(cls, key: str) -> bool:
        for root in cls.PROTECTED_ROOTS:
            if key == root or key.startswith(root + "/"):
                return True
        return False


__all__ = [
    "CoreStateError",
    "CoreState",
    "IDENTITY_KEY",
    "PERSONA_KEY",
    "INTENT_KEY",
    "DEVICES_KEY",
    "TASKS_KEY",
    "RUNS_KEY",
    "STATE_KEYS",
]
