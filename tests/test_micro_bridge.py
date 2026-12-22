"""Host provider bridge: pure function calls and link failures."""
from __future__ import annotations

import ctypes.util
import sys

import pytest

from pyvdisk.micro.bridge import ProviderBridge
from pyvdisk.micro.errors import ErrorCode, MSError
from pyvdisk.micro.manifest import ExportSymbol, ProviderManifest
from pyvdisk.micro.objects import ProviderKind


def _manifest(backend="libc.so.6", exports=None):
    return ProviderManifest(
        provider_id="host-libc",
        kind=ProviderKind.HOST_LIBRARY,
        abi="ms-abi-1",
        architecture="x86_64",
        provider_version="1",
        backend=backend,
        bridge_version="1",
        exports=exports or (ExportSymbol("strlen", "strlen", ("buffer:in",), "usize"),),
    )


@pytest.mark.skipif(sys.platform == "win32", reason="libc symbol names differ on Windows")
def test_declared_pure_function():
    library = ctypes.util.find_library("c")
    if not library:
        pytest.skip("libc not found")
    bridge = ProviderBridge(_manifest(backend=library))
    assert bridge.call("strlen", b"hello") == 5


@pytest.mark.skipif(sys.platform == "win32", reason="libc symbol names differ on Windows")
def test_missing_symbol_is_elink():
    library = ctypes.util.find_library("c")
    if not library:
        pytest.skip("libc not found")
    bridge = ProviderBridge(_manifest(backend=library))
    with pytest.raises(MSError) as info:
        bridge.call("not_a_real_symbol")
    assert info.value.code is ErrorCode.MS_ELINK


def test_missing_backend_is_elink():
    bridge = ProviderBridge(_manifest(backend="/nonexistent/libnope.so"))
    with pytest.raises(MSError) as info:
        bridge.call("strlen", b"hello")
    assert info.value.code is ErrorCode.MS_ELINK
