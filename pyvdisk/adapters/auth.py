"""In-memory device credentials for optional Core Host adapters.

The store returns a bearer token only from :meth:`CredentialStore.issue` and
never includes it in a credential's serialised metadata.  Callers remain
responsible for persisting encrypted credentials when a deployment needs them
to survive a process restart.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

__all__ = ["Credential", "CredentialError", "CredentialStore"]


class CredentialError(ValueError):
    """Raised when a credential request violates its contract."""


def _now_ns() -> int:
    return time.time_ns()


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CredentialError("{0} must be a non-empty string".format(name))
    return value.strip()


@dataclass(frozen=True)
class Credential:
    """Metadata for one device credential without the bearer token."""

    credential_id: str
    device_id: str
    token_digest: str
    created_at_ns: int
    expires_at_ns: Optional[int] = None
    revoked_at_ns: Optional[int] = None

    def active(self, now_ns: Optional[int] = None) -> bool:
        now = _now_ns() if now_ns is None else int(now_ns)
        if self.revoked_at_ns is not None and now >= self.revoked_at_ns:
            return False
        return self.expires_at_ns is None or now < self.expires_at_ns

    def to_dict(self):
        """Return safe metadata suitable for diagnostics or persistence."""
        return {
            "credential_id": self.credential_id,
            "device_id": self.device_id,
            "token_digest": self.token_digest,
            "created_at_ns": self.created_at_ns,
            "expires_at_ns": self.expires_at_ns,
            "revoked_at_ns": self.revoked_at_ns,
        }


class CredentialStore:
    """Issue, verify, rotate and revoke device bearer credentials."""

    def __init__(self) -> None:
        self._credentials: Dict[str, Credential] = {}
        self._current_by_device: Dict[str, str] = {}

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def issue(
        self,
        device_id: str,
        *,
        ttl_seconds: Optional[int] = None,
        credential_id: Optional[str] = None,
        token: Optional[str] = None,
        now_ns: Optional[int] = None,
    ) -> Tuple[Credential, str]:
        device_id = _require_text(device_id, "device_id")
        if ttl_seconds is not None and (
            isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int)
            or ttl_seconds <= 0
        ):
            raise CredentialError("ttl_seconds must be a positive int or None")
        token = _require_text(token, "token") if token is not None else secrets.token_urlsafe(32)
        credential_id = credential_id or "cred-" + uuid.uuid4().hex[:16]
        credential_id = _require_text(credential_id, "credential_id")
        now = _now_ns() if now_ns is None else int(now_ns)
        expires = None if ttl_seconds is None else now + ttl_seconds * 1_000_000_000
        credential = Credential(
            credential_id=credential_id,
            device_id=device_id,
            token_digest=self._digest(token),
            created_at_ns=now,
            expires_at_ns=expires,
        )
        previous_id = self._current_by_device.get(device_id)
        if previous_id is not None:
            self.revoke(previous_id, now_ns=now)
        self._credentials[credential_id] = credential
        self._current_by_device[device_id] = credential_id
        return credential, token

    def get(self, credential_id: str) -> Optional[Credential]:
        return self._credentials.get(credential_id)

    def current(self, device_id: str) -> Optional[Credential]:
        credential_id = self._current_by_device.get(device_id)
        return self._credentials.get(credential_id) if credential_id else None

    def verify(self, device_id: str, token: str, *, now_ns: Optional[int] = None) -> Optional[Credential]:
        device_id = _require_text(device_id, "device_id")
        token = _require_text(token, "token")
        credential = self.current(device_id)
        if credential is None or not credential.active(now_ns):
            return None
        if not hmac.compare_digest(credential.token_digest, self._digest(token)):
            return None
        return credential

    def revoke(self, credential_id: str, *, now_ns: Optional[int] = None) -> Credential:
        credential_id = _require_text(credential_id, "credential_id")
        credential = self._credentials.get(credential_id)
        if credential is None:
            raise CredentialError("unknown credential: {0}".format(credential_id))
        if credential.revoked_at_ns is None:
            now = _now_ns() if now_ns is None else int(now_ns)
            credential = Credential(
                credential_id=credential.credential_id,
                device_id=credential.device_id,
                token_digest=credential.token_digest,
                created_at_ns=credential.created_at_ns,
                expires_at_ns=credential.expires_at_ns,
                revoked_at_ns=now,
            )
            self._credentials[credential_id] = credential
            if self._current_by_device.get(credential.device_id) == credential_id:
                self._current_by_device.pop(credential.device_id, None)
        return credential

    def revoke_device(self, device_id: str, *, now_ns: Optional[int] = None) -> Optional[Credential]:
        current = self.current(_require_text(device_id, "device_id"))
        return self.revoke(current.credential_id, now_ns=now_ns) if current else None

    def rotate(self, device_id: str, *, ttl_seconds: Optional[int] = None,
               now_ns: Optional[int] = None) -> Tuple[Credential, str]:
        return self.issue(device_id, ttl_seconds=ttl_seconds, now_ns=now_ns)
