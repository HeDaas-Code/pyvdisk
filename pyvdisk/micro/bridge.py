"""Host Provider Bridge: declared pure functions only, never raw pointers."""
from __future__ import annotations

import ctypes

from .errors import ErrorCode, MSError
from .manifest import ProviderManifest
from .objects import ProviderKind


class ProviderBridge:
    """Loads a host library through ctypes and exposes only declared exports."""

    def __init__(self, manifest):
        # type: (ProviderManifest) -> None
        if not isinstance(manifest, ProviderManifest):
            raise TypeError("manifest must be a ProviderManifest")
        if manifest.kind is not ProviderKind.HOST_LIBRARY:
            raise MSError(ErrorCode.MS_EINVAL, "bridge requires a HOST_LIBRARY provider")
        self.manifest = manifest
        self._library = None

    def _load(self):
        if self._library is not None:
            return self._library
        try:
            self._library = ctypes.CDLL(self.manifest.backend)
        except OSError as exc:
            raise MSError(
                ErrorCode.MS_ELINK,
                "cannot load host provider",
                detail={"backend": self.manifest.backend, "error": repr(exc)},
            )
        return self._library

    def spec(self, symbol):
        for export in self.manifest.exports:
            if export.symbol == symbol or export.bridge_id == symbol:
                return export
        raise MSError(
            ErrorCode.MS_ELINK,
            "provider does not export this symbol",
            detail={"provider": self.manifest.provider_id, "symbol": symbol},
        )

    def call(self, symbol, *args):
        export = self.spec(symbol)
        library = self._load()
        try:
            function = getattr(library, export.symbol)
        except AttributeError:
            raise MSError(
                ErrorCode.MS_ELINK,
                "host library is missing the export",
                detail={"backend": self.manifest.backend, "symbol": export.symbol},
            )
        mapped = []
        for index, token in enumerate(export.args):
            value = args[index] if index < len(args) else 0
            if str(token).startswith("buffer:"):
                mapped.append(bytes(value))
            else:
                mapped.append(int(value))
        try:
            result = function(*mapped)
        except (ctypes.ArgumentError, OSError, ValueError) as exc:
            raise MSError(
                ErrorCode.MS_EIO,
                "host provider call failed",
                detail={"provider": self.manifest.provider_id, "symbol": export.symbol, "error": repr(exc)},
            )
        return None if str(export.returns).lower() == "void" else int(result)

    def close(self):
        self._library = None
