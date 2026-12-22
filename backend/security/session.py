"""Local loopback session store for the fixed visual confirmation gateway.

Only the local fixed UI (P4) may create sessions and issue confirmation
proofs. This module is server-side; nothing here is reachable from the CLI.
Sessions are short-lived, bound to one loopback origin, and carry a CSRF
token compared in constant time.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlparse

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_TTL_S = 3600.0


class SessionError(Exception):
    """Session / origin / CSRF failure. Always maps to APPROVAL_REQUIRED."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_loopback_origin(origin: str) -> str:
    """Accept only http://<loopback>[:port] origins (no path, no credentials)."""
    if not isinstance(origin, str) or not origin.strip():
        raise SessionError("ORIGIN_REJECTED", "origin header is required")
    raw = origin.strip()
    parsed = urlparse(raw)
    if parsed.scheme != "http":
        raise SessionError("ORIGIN_REJECTED", "origin must use http on loopback")
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise SessionError("ORIGIN_REJECTED", "origin must be a bare scheme://host[:port]")
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise SessionError("ORIGIN_REJECTED", "origin must be loopback (127.0.0.1 / localhost / ::1)")
    if parsed.port is None:
        return f"http://{host}"
    return f"http://{host}:{parsed.port}"


@dataclass
class LocalSession:
    session_id: str
    csrf_token: str
    origin: str
    actor: str
    channel: str
    created_at: float
    expires_at: float

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "origin": self.origin,
            "actor": self.actor,
            "channel": self.channel,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


class LocalSessionStore:
    """In-memory session registry owned by the local server process."""

    def __init__(self, *, ttl_s: float = DEFAULT_TTL_S, clock=time.time) -> None:
        self.ttl_s = float(ttl_s)
        self._clock = clock
        self._sessions: dict[str, LocalSession] = {}
        self._lock = threading.Lock()

    def create_session(
        self, origin: str, *, actor: str = "local-user", channel: str = "fixed_ui", ttl_s: float | None = None
    ) -> LocalSession:
        if channel != "fixed_ui":
            raise SessionError("ORIGIN_REJECTED", "only the fixed visual UI may hold a confirmation session")
        norm = normalize_loopback_origin(origin)
        now = self._clock()
        ttl = self.ttl_s if ttl_s is None else float(ttl_s)
        sess = LocalSession(
            session_id=secrets.token_urlsafe(24),
            csrf_token=secrets.token_urlsafe(32),
            origin=norm,
            actor=actor,
            channel=channel,
            created_at=now,
            expires_at=now + ttl,
        )
        with self._lock:
            self._sessions[sess.session_id] = sess
        return sess

    def revoke(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def validate(self, *, session_id: str, csrf_token: str, origin: str) -> LocalSession:
        if not session_id or not csrf_token:
            raise SessionError("APPROVAL_REQUIRED", "local session and CSRF token are required")
        norm_origin = normalize_loopback_origin(origin)
        with self._lock:
            sess = self._sessions.get(session_id)
        if sess is None:
            raise SessionError("APPROVAL_REQUIRED", "unknown or revoked local session")
        if sess.channel != "fixed_ui":
            raise SessionError("APPROVAL_REQUIRED", "session is not bound to the fixed visual UI")
        if self._clock() > sess.expires_at:
            raise SessionError("APPROVAL_REQUIRED", "local session expired")
        if not hmac.compare_digest(str(csrf_token), sess.csrf_token):
            raise SessionError("CSRF_INVALID", "CSRF token mismatch")
        if norm_origin != sess.origin:
            raise SessionError("ORIGIN_REJECTED", "request origin does not match the session origin")
        return sess
