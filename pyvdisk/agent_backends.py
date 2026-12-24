"""Explicit, replaceable state backends for the agent core (Loom).

The facade in :mod:`pyvdisk.agent` historically read and wrote one
``CheckpointStore`` bolted to a ``DataDisk``.  That is one backend, not the only
one: a host application may keep agent state in its own database, in a scoped
namespace of a shared image, or in a throwaway dict during tests.

This module gives that choice a name.  Every backend here is *duck-shaped* like
``pyvdisk.infrastructure.checkpoint.CheckpointStore``::

    get(key, default=None) -> Any
    set(key, value) -> None
    keys() -> List[str]

``keys()`` is diagnostic surface, not a query API: it exists so
:class:`BackendDoctor` can say "this store has the core namespaces and they are
well formed".  A backend that cannot enumerate its keys may omit the method or
degrade it to ``[]``; :class:`CheckpointBackend` does exactly that when the
wrapped store has no ``keys()``.

Nothing here imports the disk layer at module scope, starts a thread or opens a
file: ``open_data_disk_backend`` imports ``DataDisk`` lazily, so importing this
module stays cheap and side-effect free.  Stdlib only.
"""
from __future__ import annotations

import copy
import os
import threading
from typing import Any, Dict, List, Mapping, Optional, Protocol

__all__ = [
    "BackendError",
    "KeyValueBackend",
    "InMemoryBackend",
    "CheckpointBackend",
    "ScopedBackend",
    "BackendDoctor",
    "open_data_disk_backend",
    "KEY_PREFIXES",
]

#: Keys owned by the Agent Core subsystems, per ``pyvdisk.core.state`` and the
#: runtime/memory/device stores.  A backend is not required to hold any of them;
#: the doctor only complains when one is present but structurally wrong.
KEY_PREFIXES = (
    "__core_identity__",
    "__core_persona__",
    "__core_intent__",
    "__core_devices__",
    "__core_tasks__",
    "__core_runs__",
    "__devices__",
    "__device_cursors__",
    "__events__",
    "__memory__",
    "__capabilities__",
)

_MISSING = object()


class BackendError(RuntimeError):
    """Raised when a backend cannot honour a read, write or diagnosis request."""


class KeyValueBackend(Protocol):
    """The storage contract the agent core needs; same shape as CheckpointStore."""

    def get(self, key: str, default: Any = None) -> Any:  # pragma: no cover - protocol
        ...

    def set(self, key: str, value: Any) -> None:  # pragma: no cover - protocol
        ...

    def keys(self) -> List[str]:  # pragma: no cover - protocol
        ...


# --- helpers -----------------------------------------------------------------


def _check_key(key: Any) -> str:
    if not isinstance(key, str) or not key.strip():
        raise BackendError("key must be a non-empty string, got {0!r}".format(key))
    return key


def _clone(value: Any) -> Any:
    """Detached copy of a stored value; falls back to the reference if opaque."""
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def _wrap(backend: Any, role: str) -> "KeyValueBackend":
    if backend is None:
        raise BackendError("{0} backend is None".format(role))
    for name in ("get", "set"):
        if not callable(getattr(backend, name, None)):
            raise BackendError(
                "{0} backend has no callable {1}()".format(role, name))
    return backend


# --- in-memory ---------------------------------------------------------------


class InMemoryBackend:
    """Dict-backed backend for tests and short-lived cores.

    Values are stored and returned as detached deep copies, so mutating a value
    read out of the backend — or the dict handed to :meth:`restore` — never
    rewrites stored state.  That is what makes snapshot round-trips meaningful.
    """

    def __init__(self, initial: Optional[Mapping] = None) -> None:
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {}
        if initial is not None:
            if not isinstance(initial, Mapping):
                raise BackendError("initial must be a mapping")
            for key, value in initial.items():
                self._data[_check_key(key)] = _clone(value)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if key not in self._data:
                return default
            return _clone(self._data[key])

    def set(self, key: str, value: Any) -> None:
        key = _check_key(key)
        with self._lock:
            self._data[key] = _clone(value)

    def keys(self) -> List[str]:
        with self._lock:
            return sorted(self._data)

    def snapshot(self) -> Dict[str, Any]:
        """Every live key/value pair, as a detached dict."""
        with self._lock:
            return {key: _clone(value) for key, value in self._data.items()}

    def restore(self, data: Mapping) -> None:
        """Replace all contents with ``data`` (deep-copied in)."""
        if not isinstance(data, Mapping):
            raise BackendError("restore expects a mapping")
        fresh = {_check_key(key): _clone(value) for key, value in data.items()}
        with self._lock:
            self._data = fresh

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __repr__(self) -> str:
        return "InMemoryBackend(keys={0})".format(len(self))


# --- checkpoint store adapter ------------------------------------------------


def _store_keys(store: Any) -> List[str]:
    """Best-effort key enumeration for a CheckpointStore-shaped object.

    ``CheckpointStore`` keeps its payload in ``.data`` and exposes no ``keys()``;
    a host store may expose either, both or neither.  Neither means the backend
    cannot enumerate and returns ``[]`` rather than raising — reads and writes
    still work, only diagnosis is degraded.
    """
    enumerated = getattr(store, "keys", None)
    if callable(enumerated):
        try:
            raw = enumerated()
        except Exception:
            return []
        if raw is None:
            return []
        try:
            return sorted({str(item) for item in raw})
        except TypeError:
            return []
    data = getattr(store, "data", None)
    if isinstance(data, dict):
        return sorted(str(key) for key in data)
    return []


class CheckpointBackend:
    """Adapt one ``CheckpointStore`` (or anything with ``get``/``set``)."""

    def __init__(self, store: Any) -> None:
        self._store = _wrap(store, "checkpoint")

    @property
    def store(self) -> Any:
        """The wrapped store, so callers can reach store-specific behaviour."""
        return self._store

    def get(self, key: str, default: Any = None) -> Any:
        _check_key(key)
        return self._store.get(key, default)

    def set(self, key: str, value: Any) -> None:
        _check_key(key)
        self._store.set(key, value)

    def keys(self) -> List[str]:
        return _store_keys(self._store)

    def __repr__(self) -> str:
        return "CheckpointBackend(store={0})".format(type(self._store).__name__)


# --- scoping -----------------------------------------------------------------


class ScopedBackend:
    """Prefix one shared backend so several agents on one disk never collide.

    Physical key = ``prefix + "/" + logical_key``.  ``keys()`` reports logical
    keys only, and never a key belonging to another scope.
    """

    SEPARATOR = "/"

    def __init__(self, backend: KeyValueBackend, prefix: str) -> None:
        self._backend = _wrap(backend, "scoped")
        if not isinstance(prefix, str):
            raise BackendError("prefix must be a string, got {0!r}".format(prefix))
        if not prefix:
            raise BackendError("prefix must be non-empty")
        if any(ch.isspace() for ch in prefix):
            raise BackendError("prefix must not contain whitespace: {0!r}".format(prefix))
        if self.SEPARATOR in prefix:
            raise BackendError(
                "prefix must not contain {0!r}: {1!r}".format(self.SEPARATOR, prefix))
        self._prefix = prefix

    @property
    def prefix(self) -> str:
        return self._prefix

    @property
    def backend(self) -> KeyValueBackend:
        return self._backend

    def _physical(self, key: str) -> str:
        return self._prefix + self.SEPARATOR + _check_key(key)

    def get(self, key: str, default: Any = None) -> Any:
        return self._backend.get(self._physical(key), default)

    def set(self, key: str, value: Any) -> None:
        self._backend.set(self._physical(key), value)

    def keys(self) -> List[str]:
        head = self._prefix + self.SEPARATOR
        enumerated = getattr(self._backend, "keys", None)
        if not callable(enumerated):
            return []
        try:
            raw = enumerated()
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        return sorted(
            str(key)[len(head):]
            for key in raw
            if isinstance(key, str) and key.startswith(head) and len(key) > len(head)
        )

    def __repr__(self) -> str:
        return "ScopedBackend(prefix={0!r})".format(self._prefix)


# --- data disk ---------------------------------------------------------------


def open_data_disk_backend(path: str, *, size_bytes: Optional[int] = None,
                           create_if_missing: bool = False):
    """Open an image and return ``(backend, disk)`` over its checkpoint store.

    The image is created only when ``create_if_missing`` **and** ``size_bytes``
    are both given; passing one without the other never silently invents a size.
    The returned ``disk`` is mounted and owned by the caller: close it.
    """
    if not isinstance(path, (str, os.PathLike)):
        raise BackendError("path must be a str or os.PathLike")
    target = os.fspath(path)
    if not isinstance(target, str) or not target.strip():
        raise BackendError("path must be a non-empty string")
    if size_bytes is not None:
        if not isinstance(size_bytes, int) or isinstance(size_bytes, bool):
            raise BackendError("size_bytes must be an int")
        if size_bytes <= 0:
            raise BackendError("size_bytes must be > 0")

    from .infrastructure.disk import DataDisk  # lazy: keep this module import-light

    exists = os.path.exists(target)
    if not exists:
        if not create_if_missing:
            raise BackendError("image does not exist: {0}".format(target))
        if size_bytes is None:
            raise BackendError(
                "create_if_missing needs size_bytes to size the new image")
        if size_bytes < 1:
            raise BackendError("size_bytes must be > 0")
        DataDisk.create(target, size_bytes)

    disk = DataDisk(target)
    disk.mount()
    try:
        backend = CheckpointBackend(disk.checkpoints)
    except Exception:
        try:
            disk.close()
        except Exception:
            pass
        raise
    return backend, disk


# --- diagnosis ---------------------------------------------------------------


class BackendDoctor:
    """Read-only health check for a backend: does it look usable, and sane?"""

    def __init__(self, backend: Optional[KeyValueBackend]) -> None:
        self._backend = backend

    @property
    def backend(self) -> Optional[KeyValueBackend]:
        return self._backend

    def report(self) -> Dict[str, Any]:
        """``{"ok", "keys", "reserved_keys", "problems"}``; read-only."""
        problems: List[str] = []
        keys: List[str] = []
        reserved: List[str] = []

        backend = self._backend
        if backend is None:
            return {
                "ok": False,
                "keys": [],
                "reserved_keys": [],
                "problems": ["backend is None"],
            }

        reader = getattr(backend, "get", None)
        writer = getattr(backend, "set", None)
        if not callable(reader):
            problems.append("backend has no callable get()")
        if not callable(writer):
            problems.append("backend has no callable set()")

        enumerator = getattr(backend, "keys", None)
        if not callable(enumerator):
            problems.append("backend has no callable keys()")
        else:
            try:
                raw = enumerator()
            except Exception as exc:
                problems.append("keys() raised {0!r}".format(exc))
                raw = None
            if raw is not None:
                if isinstance(raw, list):
                    keys = [str(item) for item in raw]
                else:
                    problems.append(
                        "keys() returned {0}, expected list".format(
                            type(raw).__name__))

        for key in KEY_PREFIXES:
            if not callable(reader):
                break
            try:
                value = reader(key, _MISSING)
            except Exception as exc:
                problems.append("get({0!r}) raised {1!r}".format(key, exc))
                continue
            if value is _MISSING or value is None:
                continue
            reserved.append(key)
            if not isinstance(value, dict):
                problems.append(
                    "reserved key {0} holds {1}, expected dict".format(
                        key, type(value).__name__))

        return {
            "ok": not problems,
            "keys": keys,
            "reserved_keys": reserved,
            "problems": problems,
        }

    def __repr__(self) -> str:
        return "BackendDoctor(backend={0})".format(
            type(self._backend).__name__ if self._backend is not None else None)
