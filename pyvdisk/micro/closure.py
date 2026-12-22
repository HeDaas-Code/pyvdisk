"""Dependency closure and executability verdict."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from .manifest import ProgramManifest, ProviderManifest, RuntimeManifest


@dataclass(frozen=True)
class Verdict:
    executable: bool
    missing: Tuple[Dict[str, Any], ...] = ()
    incompatible: Tuple[Dict[str, Any], ...] = ()
    denied_capabilities: Tuple[str, ...] = ()
    closures_hash: str = ""


def check_closure(
    program,  # type: ProgramManifest
    runtime,  # type: RuntimeManifest
    *,
    providers=(),  # type: Iterable[ProviderManifest]
    granted=(),  # type: Iterable[str]
    library_exists=None,  # type: Optional[Callable[[str], bool]]
):
    # type: (...) -> Verdict
    providers = tuple(providers)
    missing = []
    incompatible = []
    if program.runtime != runtime.runtime_id:
        incompatible.append({"kind": "runtime", "required": program.runtime, "available": runtime.runtime_id})
    if program.runtime_version != runtime.version:
        incompatible.append({"kind": "runtime-version", "required": program.runtime_version, "available": runtime.version})
    if program.abi != runtime.abi:
        incompatible.append({"kind": "abi", "required": program.abi, "available": runtime.abi})
    if program.architecture != runtime.architecture:
        incompatible.append({"kind": "architecture", "required": program.architecture, "available": runtime.architecture})
    provider_ids = {provider.provider_id for provider in providers}
    for library in runtime.libraries:
        if library.source == "host-provider" and library.provider not in provider_ids:
            missing.append({"kind": "provider", "name": library.provider, "required_by": library.name})
        if library.source == "guest" and library_exists is not None and not library_exists(library.name):
            missing.append({"kind": "library", "name": library.name, "required_by": program.program_id})
    granted_set = set(str(item) for item in granted)
    denied = []
    for provider in providers:
        for requirement in provider.requires:
            if requirement not in granted_set:
                denied.append(requirement)
    fingerprint = hashlib.sha256(
        repr(
            (
                program.program_id,
                program.runtime,
                program.runtime_version,
                runtime.version,
                sorted(provider_ids),
                sorted(granted_set),
            )
        ).encode("utf-8")
    ).hexdigest()
    return Verdict(
        executable=not missing and not incompatible and not denied,
        missing=tuple(missing),
        incompatible=tuple(incompatible),
        denied_capabilities=tuple(sorted(set(denied))),
        closures_hash=fingerprint,
    )
