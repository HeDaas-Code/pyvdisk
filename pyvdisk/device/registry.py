"""Device registry: durable lifecycle + capability index for Agent bodies.

The registry is the only writer of ``DeviceRecord.lifecycle``. Every transition
goes through :meth:`pyvdisk.core.records.DeviceRecord.transition` so that the
``LIFECYCLE_TRANSITIONS`` table stays the single source of truth; illegal moves
surface as :class:`DeviceError` instead of :class:`SchemaError`.

Persistence uses the same store shape as the checkpoint layer: an object with
``get(key)``/``set(key, value)`` where values are plain JSON-able dicts. The
device table lives under the fixed key ``__devices__`` and holds
``{device_id: DeviceRecord.to_dict()}``. Read cursors live under a separate
key so the device-table payload stays exactly that shape.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from ..core.records import DeviceRecord, LIFECYCLE_TRANSITIONS, SchemaError

DEVICES_KEY = "__devices__"
CURSORS_KEY = "__device_cursors__"

DEFAULT_TIMEOUT_NS = 10_000_000_000


class DeviceError(RuntimeError):
    """Raised when a registry operation is invalid for the device's state."""


class _MemoryStore:
    """Minimal in-process store with the checkpoint get/set contract."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value


def _store_get(store: Any, key: str, default: Any = None) -> Any:
    try:
        value = store.get(key, default)
    except TypeError:
        value = store.get(key)
    return default if value is None else value


class DeviceRegistry:
    """Lifecycle, capability and cursor bookkeeping for devices."""

    def __init__(self, store: Optional[Any] = None, timeout_ns: int = DEFAULT_TIMEOUT_NS) -> None:
        if timeout_ns <= 0:
            raise DeviceError("timeout_ns must be > 0, got {0!r}".format(timeout_ns))
        self.store = store if store is not None else _MemoryStore()
        self.timeout_ns = int(timeout_ns)
        self._lock = getattr(self.store, "_lock", None) or threading.RLock()

    # -- persistence ---------------------------------------------------------

    def _load_devices(self) -> Dict[str, DeviceRecord]:
        raw = _store_get(self.store, DEVICES_KEY, {})
        if not isinstance(raw, dict):
            raise DeviceError("corrupt device table at {0!r}: expected dict".format(DEVICES_KEY))
        devices: Dict[str, DeviceRecord] = {}
        for device_id, payload in raw.items():
            if not isinstance(payload, dict):
                raise DeviceError("corrupt device entry {0!r}: expected dict".format(device_id))
            try:
                record = DeviceRecord.from_dict(payload)
            except (SchemaError, TypeError) as exc:
                raise DeviceError("corrupt device entry {0!r}: {1}".format(device_id, exc))
            devices[device_id] = record
        return devices

    def _save_devices(self, devices: Dict[str, DeviceRecord]) -> None:
        self.store.set(DEVICES_KEY, {key: rec.to_dict() for key, rec in devices.items()})

    def _load_cursors(self) -> Dict[str, int]:
        raw = _store_get(self.store, CURSORS_KEY, {})
        if not isinstance(raw, dict):
            raise DeviceError("corrupt cursor table at {0!r}: expected dict".format(CURSORS_KEY))
        cursors: Dict[str, int] = {}
        for device_id, value in raw.items():
            if not isinstance(value, int) or value < 0:
                raise DeviceError("corrupt cursor for {0!r}: {1!r}".format(device_id, value))
            cursors[device_id] = value
        return cursors

    def _save_cursors(self, cursors: Dict[str, int]) -> None:
        self.store.set(CURSORS_KEY, dict(cursors))

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _require(record: Optional[DeviceRecord], device_id: str) -> DeviceRecord:
        if record is None:
            raise DeviceError("unknown device {0!r}".format(device_id))
        return record

    def _transition(self, device_id: str, target: str) -> DeviceRecord:
        with self._lock:
            devices = self._load_devices()
            record = self._require(devices.get(device_id), device_id)
            try:
                nxt = record.transition(target)
            except SchemaError as exc:
                raise DeviceError(str(exc))
            devices[device_id] = nxt
            self._save_devices(devices)
            return nxt

    def _update(self, device_id: str, mutate) -> DeviceRecord:
        with self._lock:
            devices = self._load_devices()
            record = self._require(devices.get(device_id), device_id)
            nxt = mutate(record.copy())
            nxt.version = record.version + 1
            nxt.updated_at_ns = time.time_ns()
            nxt = nxt.validate()
            devices[device_id] = nxt
            self._save_devices(devices)
            return nxt

    # -- registration --------------------------------------------------------

    def register(self, record: DeviceRecord) -> DeviceRecord:
        """First registration: lifecycle forced to ``inactive``, version reset to 1."""
        if not isinstance(record, DeviceRecord):
            raise DeviceError("register expects a DeviceRecord, got {0}".format(type(record).__name__))
        with self._lock:
            devices = self._load_devices()
            if record.device_id in devices:
                raise DeviceError("device {0!r} already registered".format(record.device_id))
            fresh = record.copy()
            fresh.lifecycle = "inactive"
            fresh.version = 1
            now = time.time_ns()
            fresh.registered_at_ns = record.registered_at_ns or now
            fresh.updated_at_ns = now
            if not fresh.last_heartbeat_ns:
                fresh.last_heartbeat_ns = now
            fresh.capabilities = _dedupe(fresh.capabilities)
            fresh = fresh.validate()
            devices[fresh.device_id] = fresh
            self._save_devices(devices)
            return fresh

    def get(self, device_id: str) -> Optional[DeviceRecord]:
        with self._lock:
            return self._load_devices().get(device_id)

    def list(self, agent_id: Optional[str] = None,
             lifecycle: Optional[str] = None) -> List[DeviceRecord]:
        with self._lock:
            devices = list(self._load_devices().values())
        return [rec for rec in devices
                if (agent_id is None or rec.agent_id == agent_id)
                and (lifecycle is None or rec.lifecycle == lifecycle)]

    # -- lifecycle -----------------------------------------------------------

    def activate(self, device_id: str) -> DeviceRecord:
        return self._transition(device_id, "active")

    def deactivate(self, device_id: str) -> DeviceRecord:
        return self._transition(device_id, "inactive")

    def degrade(self, device_id: str) -> DeviceRecord:
        return self._transition(device_id, "degraded")

    def recover(self, device_id: str) -> DeviceRecord:
        """Walk a device back to ``active``.

        ``degraded -> recovering -> active`` (two edges, both through
        ``DeviceRecord.transition``); a device already in ``recovering`` only
        takes the last edge.
        """
        record = self.get(device_id)
        self._require(record, device_id)
        if record.lifecycle == "degraded":
            self._transition(device_id, "recovering")
        elif record.lifecycle != "recovering":
            raise DeviceError("cannot recover device {0!r} from lifecycle {1!r}".format(
                device_id, record.lifecycle))
        return self._transition(device_id, "active")

    def remove(self, device_id: str) -> bool:
        with self._lock:
            devices = self._load_devices()
            if device_id not in devices:
                return False
            del devices[device_id]
            self._save_devices(devices)
            cursors = self._load_cursors()
            if device_id in cursors:
                del cursors[device_id]
                self._save_cursors(cursors)
            return True

    # -- heartbeat -----------------------------------------------------------

    def heartbeat(self, device_id: str, now_ns: Optional[int] = None) -> DeviceRecord:
        """Refresh ``last_heartbeat_ns`` and bump version; lifecycle untouched."""
        stamp = time.time_ns() if now_ns is None else int(now_ns)

        def mutate(rec: DeviceRecord) -> DeviceRecord:
            rec.last_heartbeat_ns = stamp
            return rec

        return self._update(device_id, mutate)

    def stale_devices(self, now_ns: Optional[int] = None) -> List[DeviceRecord]:
        now = time.time_ns() if now_ns is None else int(now_ns)
        out: List[DeviceRecord] = []
        for rec in self.list():
            if rec.lifecycle != "active":
                continue
            if now - rec.last_heartbeat_ns > self.timeout_ns:
                out.append(rec)
        return out

    # -- capability index ----------------------------------------------------

    def find_capability(self, capability: str, agent_id: Optional[str] = None,
                        lifecycle: Optional[str] = "active") -> List[DeviceRecord]:
        return [rec for rec in self.list(agent_id=agent_id, lifecycle=lifecycle)
                if capability in rec.capabilities]

    def set_capabilities(self, device_id: str, capabilities: List[str]) -> DeviceRecord:
        if isinstance(capabilities, str):
            raise DeviceError("capabilities must be a list of names, not a string")
        cleaned = _dedupe(capabilities)
        for name in cleaned:
            if not isinstance(name, str) or not name.strip():
                raise DeviceError("capability names must be non-empty strings")

        def mutate(rec: DeviceRecord) -> DeviceRecord:
            rec.capabilities = cleaned
            return rec

        return self._update(device_id, mutate)

    # -- read cursor ---------------------------------------------------------

    def cursor(self, device_id: str) -> int:
        with self._lock:
            if device_id not in self._load_devices():
                raise DeviceError("unknown device {0!r}".format(device_id))
            return self._load_cursors().get(device_id, 0)

    def advance_cursor(self, device_id: str, sequence: int) -> int:
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            raise DeviceError("sequence must be an int, got {0!r}".format(sequence))
        if sequence < 0:
            raise DeviceError("sequence must be >= 0, got {0}".format(sequence))
        with self._lock:
            if device_id not in self._load_devices():
                raise DeviceError("unknown device {0!r}".format(device_id))
            cursors = self._load_cursors()
            current = cursors.get(device_id, 0)
            if sequence < current:
                raise DeviceError(
                    "cursor for {0!r} would go backwards: {1} -> {2}".format(
                        device_id, current, sequence))
            if sequence > current:
                cursors[device_id] = sequence
                self._save_cursors(cursors)
            return cursors.get(device_id, 0)


def _dedupe(names: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for name in names or []:
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


__all__ = ["DeviceError", "DeviceRegistry", "DEVICES_KEY", "CURSORS_KEY",
           "DEFAULT_TIMEOUT_NS", "LIFECYCLE_TRANSITIONS"]
