"""Runtime, program and provider manifests for ms-abi-1."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .errors import ErrorCode, MSError
from .objects import ProviderKind

MANIFEST_ABI = "ms-abi-1"

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")
_SIZE_SUFFIXES = {
    "": 1,
    "B": 1,
    "KB": 1000,
    "MB": 1000 ** 2,
    "GB": 1000 ** 3,
    "TB": 1000 ** 4,
    "KIB": 1024,
    "MIB": 1024 ** 2,
    "GIB": 1024 ** 3,
    "TIB": 1024 ** 4,
}


def parse_size(text):
    # type: (str) -> int
    match = _SIZE_RE.match(str(text))
    if not match:
        raise MSError(ErrorCode.MS_EINVAL, "invalid size literal", detail={"value": text})
    number, suffix = match.groups()
    multiplier = _SIZE_SUFFIXES.get(suffix.upper())
    if multiplier is None:
        raise MSError(ErrorCode.MS_EINVAL, "unknown size suffix", detail={"suffix": suffix})
    return int(float(number) * multiplier)


def verify_sha256(payload, expected):
    # type: (bytes, str) -> bool
    if not isinstance(payload, (bytes, bytearray)):
        raise MSError(ErrorCode.MS_EINVAL, "payload must be bytes")
    value = str(expected)
    if value.startswith("sha256:"):
        value = value[len("sha256:"):]
    if not re.match(r"^[0-9a-fA-F]{64}$", value):
        raise MSError(ErrorCode.MS_EINVAL, "invalid sha256 digest", detail={"value": expected})
    return hashlib.sha256(bytes(payload)).hexdigest().lower() == value.lower()


def _require(mapping, key, types, where):
    # type: (Mapping, str, tuple, str) -> Any
    if key not in mapping:
        raise MSError(ErrorCode.MS_EINVAL, "missing manifest field", detail={"field": key, "where": where})
    value = mapping[key]
    if types and not isinstance(value, types):
        raise MSError(
            ErrorCode.MS_EINVAL,
            "manifest field has wrong type",
            detail={"field": key, "where": where, "expected": [t.__name__ for t in types]},
        )
    if isinstance(value, str) and not value:
        raise MSError(ErrorCode.MS_EINVAL, "manifest field is empty", detail={"field": key, "where": where})
    return value


def _check_abi(value, where):
    # type: (str, str) -> None
    if str(value) != MANIFEST_ABI:
        raise MSError(
            ErrorCode.MS_EABI,
            "manifest targets a different ABI",
            detail={"required": MANIFEST_ABI, "available": value, "where": where},
        )


@dataclass(frozen=True)
class LibraryRef:
    name: str
    version: str
    abi: str
    source: str = "guest"
    provider: Optional[str] = None
    hash: Optional[str] = None


@dataclass(frozen=True)
class EntrySymbols:
    init_symbol: str
    gate_symbol: str


@dataclass(frozen=True)
class Limits:
    max_memory: Optional[int] = None
    max_threads: Optional[int] = None
    max_handles: Optional[int] = None
    cpu_seconds: Optional[int] = None
    open_files: Optional[int] = None


@dataclass(frozen=True)
class RuntimeManifest:
    runtime_id: str
    version: str
    abi: str
    architecture: str
    memory_model: str
    filesystem_model: str
    hash_algorithm: str
    entry: EntrySymbols
    libraries: Tuple[LibraryRef, ...] = ()
    limits: Limits = field(default_factory=Limits)
    network: bool = False
    clock: str = "virtual-monotonic"


@dataclass(frozen=True)
class Permissions:
    read: Tuple[str, ...] = ()
    write: Tuple[str, ...] = ()
    network: bool = False
    device: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ProgramManifest:
    program_id: str
    format: str
    architecture: str
    abi: str
    entry: str
    runtime: str
    runtime_version: str
    version: str = ""
    argv: Tuple[str, ...] = ()
    permissions: Permissions = field(default_factory=Permissions)
    limits: Limits = field(default_factory=Limits)


@dataclass(frozen=True)
class ExportSymbol:
    symbol: str
    bridge_id: str
    args: Tuple[str, ...] = ()
    returns: str = "i32"


@dataclass(frozen=True)
class ProviderManifest:
    provider_id: str
    kind: ProviderKind
    abi: str
    architecture: str
    provider_version: str
    requires: Tuple[str, ...] = ()
    exports: Tuple[ExportSymbol, ...] = ()
    backend: str = ""
    bridge_version: str = ""


def parse_runtime_manifest(data):
    # type: (Mapping) -> RuntimeManifest
    if not isinstance(data, Mapping):
        raise MSError(ErrorCode.MS_EINVAL, "runtime manifest must be an object")
    runtime_id = str(_require(data, "runtime_id", (str,), "runtime"))
    version = str(_require(data, "version", (str,), "runtime"))
    abi = str(_require(data, "abi", (str,), "runtime"))
    _check_abi(abi, "runtime")
    architecture = str(_require(data, "architecture", (str,), "runtime"))
    memory_model = str(_require(data, "memory_model", (str,), "runtime"))
    filesystem_model = str(_require(data, "filesystem_model", (str,), "runtime"))
    hash_algorithm = str(_require(data, "hash_algorithm", (str,), "runtime"))
    if hash_algorithm.lower() != "sha256":
        raise MSError(ErrorCode.MS_EINVAL, "unsupported hash algorithm", detail={"value": hash_algorithm})
    entry_raw = _require(data, "entry", (Mapping,), "runtime")
    entry = EntrySymbols(
        init_symbol=str(_require(entry_raw, "init_symbol", (str,), "runtime.entry")),
        gate_symbol=str(_require(entry_raw, "gate_symbol", (str,), "runtime.entry")),
    )
    libraries = []
    raw_libraries = data.get("libraries", [])
    if not isinstance(raw_libraries, (list, tuple)):
        raise MSError(ErrorCode.MS_EINVAL, "runtime.libraries must be a list")
    for index, item in enumerate(raw_libraries):
        where = "runtime.libraries[%d]" % index
        if not isinstance(item, Mapping):
            raise MSError(ErrorCode.MS_EINVAL, "library entry must be an object", detail={"where": where})
        name = str(_require(item, "name", (str,), where))
        lib_version = str(_require(item, "version", (str,), where))
        lib_abi = str(_require(item, "abi", (str,), where))
        _check_abi(lib_abi, where)
        source = str(item.get("source", "guest"))
        if source not in ("guest", "host-provider"):
            raise MSError(ErrorCode.MS_EINVAL, "unknown library source", detail={"where": where, "value": source})
        provider = item.get("provider")
        if source == "host-provider" and not provider:
            raise MSError(ErrorCode.MS_EINVAL, "host-provider library needs provider", detail={"where": where})
        libraries.append(
            LibraryRef(
                name=name,
                version=lib_version,
                abi=lib_abi,
                source=source,
                provider=None if provider is None else str(provider),
                hash=None if item.get("hash") is None else str(item.get("hash")),
            )
        )
    limits = _parse_limits(data.get("limits") or {}, "runtime.limits")
    return RuntimeManifest(
        runtime_id=runtime_id,
        version=version,
        abi=abi,
        architecture=architecture,
        memory_model=memory_model,
        filesystem_model=filesystem_model,
        hash_algorithm=hash_algorithm,
        entry=entry,
        libraries=tuple(libraries),
        limits=limits,
        network=bool(data.get("network", False)),
        clock=str(data.get("clock", "virtual-monotonic")),
    )


def parse_program_manifest(data):
    # type: (Mapping) -> ProgramManifest
    if not isinstance(data, Mapping):
        raise MSError(ErrorCode.MS_EINVAL, "program manifest must be an object")
    program_id = str(_require(data, "program_id", (str,), "program"))
    fmt = str(_require(data, "format", (str,), "program"))
    architecture = str(_require(data, "architecture", (str,), "program"))
    abi = str(_require(data, "abi", (str,), "program"))
    _check_abi(abi, "program")
    entry = str(_require(data, "entry", (str,), "program"))
    runtime = str(_require(data, "runtime", (str,), "program"))
    runtime_version = str(_require(data, "runtime_version", (str,), "program"))
    argv_raw = data.get("argv", [])
    if not isinstance(argv_raw, (list, tuple)) or any(not isinstance(item, str) for item in argv_raw):
        raise MSError(ErrorCode.MS_EINVAL, "program.argv must be a list of strings")
    permissions_raw = data.get("permissions") or {}
    if not isinstance(permissions_raw, Mapping):
        raise MSError(ErrorCode.MS_EINVAL, "program.permissions must be an object")
    permissions = Permissions(
        read=tuple(str(v) for v in permissions_raw.get("read", ()) or ()),
        write=tuple(str(v) for v in permissions_raw.get("write", ()) or ()),
        network=bool(permissions_raw.get("network", False)),
        device=tuple(str(v) for v in permissions_raw.get("device", ()) or ()),
    )
    return ProgramManifest(
        program_id=program_id,
        format=fmt,
        architecture=architecture,
        abi=abi,
        entry=entry,
        runtime=runtime,
        runtime_version=runtime_version,
        version=str(data.get("version", "")),
        argv=tuple(argv_raw),
        permissions=permissions,
        limits=_parse_limits(data.get("limits") or {}, "program.limits"),
    )


def parse_provider_manifest(data):
    # type: (Mapping) -> ProviderManifest
    if not isinstance(data, Mapping):
        raise MSError(ErrorCode.MS_EINVAL, "provider manifest must be an object")
    provider_id = str(_require(data, "provider_id", (str,), "provider"))
    kind_raw = str(_require(data, "kind", (str,), "provider"))
    try:
        kind = ProviderKind[kind_raw]
    except KeyError:
        raise MSError(
            ErrorCode.MS_EINVAL,
            "unknown provider kind",
            detail={"value": kind_raw, "known": [item.name for item in ProviderKind]},
        )
    abi = str(_require(data, "abi", (str,), "provider"))
    _check_abi(abi, "provider")
    architecture = str(_require(data, "architecture", (str,), "provider"))
    provider_version = str(_require(data, "provider_version", (str,), "provider"))
    backend = str(data.get("backend", ""))
    bridge_version = str(data.get("bridge_version", ""))
    if kind is ProviderKind.HOST_LIBRARY:
        if not backend:
            raise MSError(ErrorCode.MS_EINVAL, "host provider needs backend", detail={"provider": provider_id})
        if not bridge_version:
            raise MSError(ErrorCode.MS_EINVAL, "host provider needs bridge_version", detail={"provider": provider_id})
    exports = []
    raw_exports = data.get("exports", [])
    if not isinstance(raw_exports, (list, tuple)):
        raise MSError(ErrorCode.MS_EINVAL, "provider.exports must be a list")
    for index, item in enumerate(raw_exports):
        where = "provider.exports[%d]" % index
        if not isinstance(item, Mapping):
            raise MSError(ErrorCode.MS_EINVAL, "export entry must be an object", detail={"where": where})
        exports.append(
            ExportSymbol(
                symbol=str(_require(item, "symbol", (str,), where)),
                bridge_id=str(_require(item, "bridge_id", (str,), where)),
                args=tuple(str(v) for v in item.get("args", ()) or ()),
                returns=str(item.get("returns", "i32")),
            )
        )
    return ProviderManifest(
        provider_id=provider_id,
        kind=kind,
        abi=abi,
        architecture=architecture,
        provider_version=provider_version,
        requires=tuple(str(v) for v in data.get("requires", ()) or ()),
        exports=tuple(exports),
        backend=backend,
        bridge_version=bridge_version,
    )


def _parse_limits(raw, where):
    # type: (Mapping, str) -> Limits
    if not isinstance(raw, Mapping):
        raise MSError(ErrorCode.MS_EINVAL, "limits must be an object", detail={"where": where})
    return Limits(
        max_memory=parse_size(raw["max_memory"]) if "max_memory" in raw else (
            parse_size(raw["memory"]) if "memory" in raw else None
        ),
        max_threads=int(raw["max_threads"]) if "max_threads" in raw else (
            int(raw["threads"]) if "threads" in raw else None
        ),
        max_handles=int(raw["max_handles"]) if "max_handles" in raw else (
            int(raw["open_files"]) if "open_files" in raw else None
        ),
        cpu_seconds=int(raw["cpu_seconds"]) if "cpu_seconds" in raw else None,
        open_files=int(raw["open_files"]) if "open_files" in raw else None,
    )
