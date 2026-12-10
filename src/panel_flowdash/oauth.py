"""Per-user OAuth 2.1 (PKCE S256 + CIMD) with single-flight multi-process refresh for MCP servers.

Supports RFC 9728 protected-resource metadata discovery, RFC 8414 authorization
server metadata discovery, Client ID Metadata Documents (CIMD), PKCE S256
authorization code exchange, encrypted per-user (or admin-only shared) token
storage through :mod:`panel_flowdash.secret_store`, and single-flight refresh
across both threads and OS processes so rotating refresh tokens are never
replayed.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import importlib
import ipaddress
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
import typing as t
import weakref
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from panel_flowdash.auth import Identity
from panel_flowdash.mcp import MCPServerConfig, origin_base_url, url_origin
from panel_flowdash.project import FileLock
from panel_flowdash.secret_store import (
    SecretError,
    encrypt_secret,
    resolve_secret,
    storage_blocked,
)
from panel_flowdash.value_text import error_text

logger = logging.getLogger(__name__)

SHARED_USER_KEY = "__shared__"
OAUTH_DB_NAME = "oauth.db"
OAUTH_STATE_COOKIE = "fd_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600.0
DEFAULT_ACCESS_TTL_SECONDS = 600.0
DEFAULT_REFRESH_SKEW_SECONDS = 60.0
DEFAULT_REFRESH_TIMEOUT_SECONDS = 10.0
DEFAULT_LEASE_SECONDS = 15.0
EXPIRY_WARNING_DAYS = 7.0
_DISCOVERY_TTL_SECONDS = 300.0

_THREAD_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOOP_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()
_THREAD_LOCKS_GUARD = threading.Lock()


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _to_utc(value: dt.datetime | float | str | None) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(float(value), tz=dt.UTC)
    if isinstance(value, str):
        parsed = dt.datetime.fromisoformat(value)
        return (
            parsed.replace(tzinfo=dt.UTC) if parsed.tzinfo is None else parsed.astimezone(dt.UTC)
        )
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


def _thread_lock_for(scope: str, conn_key: str) -> threading.Lock:
    key = (scope, conn_key)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _async_lock_for(scope: str, conn_key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = (scope, conn_key)
    with _THREAD_LOCKS_GUARD:
        per_loop = _LOOP_LOCKS.get(loop)
        if per_loop is None:
            per_loop = {}
            _LOOP_LOCKS[loop] = per_loop
        lock = per_loop.get(key)
        if lock is None:
            lock = asyncio.Lock()
            per_loop[key] = lock
        return lock


@contextlib.asynccontextmanager
async def _acquire_thread_lock_async(tlock: threading.Lock) -> AsyncIterator[None]:
    """Acquire *tlock* without blocking worker threads or leaking on task cancellation."""
    while not tlock.acquire(blocking=False):
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        tlock.release()


class OAuthError(RuntimeError):
    """Base error for OAuth 2.1 MCP operations."""


class OAuthStorageBlockedError(OAuthError):
    """Token storage is blocked (e.g. sign-in disabled on non-localhost or missing secret key)."""


class OAuthReauthRequired(OAuthError):
    """The OAuth grant is missing, expired, or revoked and requires interactive authorization."""

    def __init__(self, message: str, *, reason: str = "not_connected"):
        super().__init__(message)
        self.reason = reason


class OAuthTransientError(OAuthError):
    """A transient network or 5xx error occurred during token refresh; stored grant is kept."""


def oauth_storage_blocked(*, signed_in: bool, is_local: bool = False) -> str | None:
    """Return why OAuth tokens cannot be stored here, or None when storage is permitted.

    Refuses per-user OAuth when sign-in is off on a non-localhost server, and
    otherwise applies :func:`panel_flowdash.secret_store.storage_blocked`
    (requiring ``cryptography``, plus ``FLOWDASH_SECRET_KEY`` when signed in).
    """
    if not signed_in and not is_local:
        return (
            "Per-user OAuth requires user sign-in on a non-localhost server. "
            "Enable Panel sign-in and set FLOWDASH_SECRET_KEY, or run on localhost."
        )
    return storage_blocked(signed_in=signed_in)


def oauth_conn_key(server_id: str, user_id: str) -> str:
    """Return the canonical storage key for *(server_id, user_id)*."""
    return f"{server_id}:{user_id}"


def oauth_user_key(config: MCPServerConfig, identity: Identity | None) -> str | None:
    """Return the user key to use for *config* and *identity* (``__shared__`` in shared mode)."""
    if config.auth is None:
        return None
    if config.auth.mode == "shared":
        return SHARED_USER_KEY
    if identity is None or not identity.user:
        return None
    return identity.user


def generate_pkce_verifier() -> str:
    """Return a high-entropy RFC 7636 PKCE code verifier (86 URL-safe characters)."""
    return secrets.token_urlsafe(64)


def pkce_s256_challenge(verifier: str) -> str:
    """Return the RFC 7636 ``S256`` code challenge for *verifier*."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def hash_token(value: str) -> str:
    """Return a SHA-256 hex digest of *value* (for state and cookie lookup without storing raw)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def safe_return_to(path: str | None, default: str = "/admin/mcp") -> str:
    """Validate *path* as a safe relative redirect path, falling back to *default*."""
    if not isinstance(path, str):
        return default
    cleaned = path.strip()
    if not cleaned or not cleaned.startswith("/") or cleaned.startswith("//"):
        return default
    if "\\" in cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return default
    parsed = urlsplit(cleaned)
    if parsed.scheme or parsed.netloc:
        return default
    return cleaned


def build_client_metadata(
    origin: str,
    *,
    client_name: str = "FlowDash",
    prefix: str = "",
) -> dict[str, t.Any]:
    """Return the Client ID Metadata Document (CIMD) JSON for a server at *origin*."""
    base = origin_base_url(origin)
    if base is None:
        raise ValueError(f"Invalid origin for CIMD metadata: {origin!r}.")
    clean_prefix = ("/" + prefix.strip("/")) if prefix.strip("/") else ""
    return {
        "client_id": f"{base}{clean_prefix}/oauth/client.json",
        "client_name": client_name,
        "redirect_uris": [f"{base}{clean_prefix}/oauth/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def _normalize_url_prefix(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if "://" in raw:
        raw = urlsplit(raw).path
    stripped = raw.strip("/")
    return f"/{stripped}" if stripped else ""


def session_url_prefix() -> str:
    """Return the active Panel/Bokeh server URL prefix (e.g. ``'/app'``), or ``''``."""
    try:
        import panel as pn

        base = _normalize_url_prefix(getattr(pn.state, "base_url", None))
        root = _normalize_url_prefix(getattr(pn.state, "_base_url", None))
        if root and base != root and not base.startswith(f"{root}/"):
            return f"{root}{base}"
        return base
    except Exception:
        return ""


def _is_loopback_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_allowed_oauth_endpoint(url: str | None, *, allow_loopback: bool) -> bool:
    origin = url_origin(url)
    if origin is None:
        return False
    scheme, host, _port = origin
    if _is_loopback_host(host):
        return allow_loopback and scheme in ("http", "https")
    return scheme == "https"


def _encode_secret_json(value: str, *, signed_in: bool) -> str:
    return json.dumps(encrypt_secret(value, signed_in=signed_in), separators=(",", ":"))


def _decode_secret_json(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise SecretError("Stored OAuth secret payload is malformed.") from exc
    return resolve_secret(payload)


@dataclass(frozen=True)
class OAuthServerMetadata:
    """Discovered RFC 9728 + RFC 8414 OAuth 2.1 metadata for an MCP server."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: str | None = None
    resource: str | None = None
    scopes_supported: tuple[str, ...] = ()
    code_challenge_methods_supported: tuple[str, ...] = ("S256",)
    iss_parameter_supported: bool = False
    client_id_metadata_document_supported: bool = False


@dataclass(frozen=True)
class OAuthConnectionInfo:
    """Non-secret metadata describing one stored OAuth connection."""

    server_id: str
    user_id: str
    status: t.Literal["active", "revoked", "expired"]
    scopes: tuple[str, ...]
    remote_principal: str | None
    remote_display_name: str | None
    authorized_at: dt.datetime
    grant_expires_at: dt.datetime | None
    access_expires_at: dt.datetime | None
    generation: int
    resource: str | None = None

    @property
    def account_label(self) -> str:
        """Human-readable account identifier for UI badges."""
        if self.remote_display_name and self.remote_principal:
            if self.remote_display_name != self.remote_principal:
                return f"{self.remote_display_name} ({self.remote_principal})"
            return self.remote_display_name
        return self.remote_display_name or self.remote_principal or ""

    def days_until_expiry(self, now: dt.datetime | None = None) -> float | None:
        """Return remaining days until ``grant_expires_at``, or None if unbounded."""
        if self.grant_expires_at is None:
            return None
        current = _utc_now() if now is None else _to_utc(now)
        assert current is not None
        return (self.grant_expires_at - current).total_seconds() / 86400.0

    def is_expired(self, now: dt.datetime | None = None) -> bool:
        """Whether this connection's grant has expired."""
        if self.status == "expired":
            return True
        days = self.days_until_expiry(now)
        return days is not None and days <= 0

    def expiring_soon(
        self, now: dt.datetime | None = None, *, warning_days: float = EXPIRY_WARNING_DAYS
    ) -> bool:
        """Whether this active connection will expire within *warning_days*."""
        if self.status != "active":
            return False
        days = self.days_until_expiry(now)
        return days is not None and 0 < days <= warning_days

    def is_usable(self, now: dt.datetime | None = None) -> bool:
        """Whether this connection is active and not expired."""
        return self.status == "active" and not self.is_expired(now)


@dataclass(frozen=True)
class TokenLease:
    """A freshly validated OAuth access token lease."""

    access_token: str
    expires_at: dt.datetime
    generation: int


@dataclass(frozen=True)
class StoredOAuthConnection:
    """Internal full connection row including encrypted token payloads."""

    conn_key: str
    server_id: str
    user_id: str
    issuer: str
    client_id: str
    token_endpoint: str
    revocation_endpoint: str | None
    resource: str | None
    scopes: tuple[str, ...]
    remote_principal: str | None
    remote_display_name: str | None
    access_token_enc: str | None
    access_expires_at: dt.datetime | None
    refresh_token_enc: str | None
    authorized_at: dt.datetime
    grant_expires_at: dt.datetime | None
    generation: int
    status: t.Literal["active", "revoked", "expired"]
    signed_in: bool
    updated_at: dt.datetime

    def to_info(self) -> OAuthConnectionInfo:
        """Return the public non-secret :class:`OAuthConnectionInfo` view."""
        return OAuthConnectionInfo(
            server_id=self.server_id,
            user_id=self.user_id,
            status=self.status,
            scopes=self.scopes,
            remote_principal=self.remote_principal,
            remote_display_name=self.remote_display_name,
            authorized_at=self.authorized_at,
            grant_expires_at=self.grant_expires_at,
            access_expires_at=self.access_expires_at,
            generation=self.generation,
            resource=self.resource,
        )


@dataclass(frozen=True)
class StoredOAuthState:
    """In-flight authorization state bound to user, session cookie, and PKCE verifier."""

    state_hash: str
    user_id: str
    server_id: str
    mode: t.Literal["user", "shared"]
    scopes: tuple[str, ...]
    code_verifier_enc: str
    redirect_uri: str
    expected_issuer: str
    iss_required: bool
    client_id: str
    token_endpoint: str
    revocation_endpoint: str | None
    resource: str | None
    return_to: str
    nonce_cookie_hash: str
    whoami_url: str | None
    grant_lifetime_days: float | None
    signed_in: bool
    expires_at: dt.datetime


class BaseOAuthStore:
    """Abstract storage interface for OAuth connections, states, and cross-process refresh locks."""

    def save_state(self, state: StoredOAuthState) -> None:
        raise NotImplementedError

    def consume_state(self, state_hash: str) -> StoredOAuthState | None:
        raise NotImplementedError

    def purge_expired_states(self, now: dt.datetime | None = None) -> int:
        raise NotImplementedError

    def save_connection(self, conn: StoredOAuthConnection) -> None:
        raise NotImplementedError

    def get_connection(self, conn_key: str) -> StoredOAuthConnection | None:
        raise NotImplementedError

    def list_connections(self, user_id: str) -> list[StoredOAuthConnection]:
        raise NotImplementedError

    def update_tokens(
        self,
        conn_key: str,
        *,
        access_token_enc: str,
        access_expires_at: dt.datetime,
        refresh_token_enc: str | None,
        generation: int,
        updated_at: dt.datetime,
    ) -> None:
        raise NotImplementedError

    def mark_status(
        self,
        conn_key: str,
        status: t.Literal["active", "revoked", "expired"],
        *,
        clear_tokens: bool = False,
        updated_at: dt.datetime | None = None,
    ) -> None:
        raise NotImplementedError

    def delete_connection(self, conn_key: str) -> bool:
        raise NotImplementedError

    @contextlib.asynccontextmanager
    async def refresh_lock(self, conn_key: str) -> AsyncIterator[None]:
        """Acquire a single-flight lock for *conn_key* across threads and processes."""
        raise NotImplementedError
        yield  # pragma: no cover


class SQLiteOAuthStore(BaseOAuthStore):
    """SQLite WAL + per-connection file lock store for single-host multi-process deployments."""

    def __init__(self, db_path: str | Path, lock_dir: str | Path | None = None):
        self.db_path = Path(db_path)
        self.lock_dir = Path(lock_dir) if lock_dir is not None else self.db_path.parent / "locks"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._scope = str(self.db_path.resolve())
        self._init_db()

    @staticmethod
    def _restrict_posix_mode(path: Path) -> None:
        if os.name == "nt":
            return
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    @contextlib.contextmanager
    def _connect(self) -> t.Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        if os.name != "nt" and not self.db_path.exists():
            try:
                fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR, 0o600)
                os.close(fd)
            except OSError:
                pass
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS oauth_connections (
                    conn_key TEXT PRIMARY KEY,
                    server_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    issuer TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    token_endpoint TEXT NOT NULL,
                    revocation_endpoint TEXT,
                    resource TEXT,
                    scopes TEXT NOT NULL,
                    remote_principal TEXT,
                    remote_display_name TEXT,
                    access_token_enc TEXT,
                    access_expires_at TEXT,
                    refresh_token_enc TEXT,
                    authorized_at TEXT NOT NULL,
                    grant_expires_at TEXT,
                    generation INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    signed_in INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_oauth_conn_user ON oauth_connections (user_id);

                CREATE TABLE IF NOT EXISTS oauth_states (
                    state_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    server_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    scopes TEXT NOT NULL,
                    code_verifier_enc TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    expected_issuer TEXT NOT NULL,
                    iss_required INTEGER NOT NULL DEFAULT 0,
                    client_id TEXT NOT NULL,
                    token_endpoint TEXT NOT NULL,
                    revocation_endpoint TEXT,
                    resource TEXT,
                    return_to TEXT NOT NULL,
                    nonce_cookie_hash TEXT NOT NULL,
                    whoami_url TEXT,
                    grant_lifetime_days REAL,
                    signed_in INTEGER NOT NULL DEFAULT 0,
                    expires_at TEXT NOT NULL
                );
                """
            )
        self._restrict_posix_mode(self.db_path)

    def _lock_path(self, conn_key: str) -> Path:
        digest = hashlib.sha256(conn_key.encode("utf-8")).hexdigest()[:24]
        return self.lock_dir / f"oauth-{digest}.lock"

    @contextlib.asynccontextmanager
    async def refresh_lock(self, conn_key: str) -> AsyncIterator[None]:
        async with _async_lock_for(self._scope, conn_key):
            tlock = _thread_lock_for(self._scope, conn_key)
            flock = FileLock(self._lock_path(conn_key))
            async with _acquire_thread_lock_async(tlock):
                guard = threading.Lock()
                aborted = False
                held = False

                def _try_acquire_guarded() -> bool:
                    nonlocal held
                    with guard:
                        if aborted:
                            return False
                    ok = flock.try_acquire()
                    if not ok:
                        return False
                    with guard:
                        if aborted:
                            flock.release()
                            return False
                        held = True
                    return True

                try:
                    while not await asyncio.to_thread(_try_acquire_guarded):
                        await asyncio.sleep(0.02)
                except BaseException:
                    need_release = False
                    with guard:
                        aborted = True
                        if held:
                            need_release = True
                            held = False
                    if need_release:
                        flock.release()
                    raise
                try:
                    yield
                finally:
                    flock.release()

    @staticmethod
    def _row_to_conn(row: tuple) -> StoredOAuthConnection:
        return StoredOAuthConnection(
            conn_key=row[0],
            server_id=row[1],
            user_id=row[2],
            issuer=row[3],
            client_id=row[4],
            token_endpoint=row[5],
            revocation_endpoint=row[6],
            resource=row[7],
            scopes=tuple(s for s in (row[8] or "").split(" ") if s),
            remote_principal=row[9],
            remote_display_name=row[10],
            access_token_enc=row[11],
            access_expires_at=_to_utc(row[12]),
            refresh_token_enc=row[13],
            authorized_at=_to_utc(row[14]) or _utc_now(),
            grant_expires_at=_to_utc(row[15]),
            generation=int(row[16]),
            status=row[17],
            signed_in=bool(row[18]),
            updated_at=_to_utc(row[19]) or _utc_now(),
        )

    @staticmethod
    def _row_to_state(row: tuple) -> StoredOAuthState:
        return StoredOAuthState(
            state_hash=row[0],
            user_id=row[1],
            server_id=row[2],
            mode=row[3],
            scopes=tuple(s for s in (row[4] or "").split(" ") if s),
            code_verifier_enc=row[5],
            redirect_uri=row[6],
            expected_issuer=row[7],
            iss_required=bool(row[8]),
            client_id=row[9],
            token_endpoint=row[10],
            revocation_endpoint=row[11],
            resource=row[12],
            return_to=row[13],
            nonce_cookie_hash=row[14],
            whoami_url=row[15],
            grant_lifetime_days=float(row[16]) if row[16] is not None else None,
            signed_in=bool(row[17]),
            expires_at=_to_utc(row[18]) or _utc_now(),
        )

    def save_state(self, state: StoredOAuthState) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT OR REPLACE INTO oauth_states (
                    state_hash, user_id, server_id, mode, scopes, code_verifier_enc,
                    redirect_uri, expected_issuer, iss_required, client_id, token_endpoint,
                    revocation_endpoint, resource, return_to, nonce_cookie_hash,
                    whoami_url, grant_lifetime_days, signed_in, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state.state_hash,
                    state.user_id,
                    state.server_id,
                    state.mode,
                    " ".join(state.scopes),
                    state.code_verifier_enc,
                    state.redirect_uri,
                    state.expected_issuer,
                    1 if state.iss_required else 0,
                    state.client_id,
                    state.token_endpoint,
                    state.revocation_endpoint,
                    state.resource,
                    state.return_to,
                    state.nonce_cookie_hash,
                    state.whoami_url,
                    state.grant_lifetime_days,
                    1 if state.signed_in else 0,
                    state.expires_at.isoformat(),
                ),
            )
            conn.execute("COMMIT")

    def consume_state(self, state_hash: str) -> StoredOAuthState | None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT state_hash, user_id, server_id, mode, scopes, code_verifier_enc,
                       redirect_uri, expected_issuer, iss_required, client_id, token_endpoint,
                       revocation_endpoint, resource, return_to, nonce_cookie_hash,
                       whoami_url, grant_lifetime_days, signed_in, expires_at
                FROM oauth_states WHERE state_hash = ?
                """,
                (state_hash,),
            ).fetchone()
            if row is not None:
                conn.execute("DELETE FROM oauth_states WHERE state_hash = ?", (state_hash,))
            conn.execute("COMMIT")
            return self._row_to_state(row) if row is not None else None

    def purge_expired_states(self, now: dt.datetime | None = None) -> int:
        cutoff = (_utc_now() if now is None else _to_utc(now)).isoformat()  # type: ignore[union-attr]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("DELETE FROM oauth_states WHERE expires_at <= ?", (cutoff,))
            conn.execute("COMMIT")
            return int(cur.rowcount or 0)

    def save_connection(self, record: StoredOAuthConnection) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT OR REPLACE INTO oauth_connections (
                    conn_key, server_id, user_id, issuer, client_id, token_endpoint,
                    revocation_endpoint, resource, scopes, remote_principal, remote_display_name,
                    access_token_enc, access_expires_at, refresh_token_enc,
                    authorized_at, grant_expires_at, generation, status, signed_in, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.conn_key,
                    record.server_id,
                    record.user_id,
                    record.issuer,
                    record.client_id,
                    record.token_endpoint,
                    record.revocation_endpoint,
                    record.resource,
                    " ".join(record.scopes),
                    record.remote_principal,
                    record.remote_display_name,
                    record.access_token_enc,
                    record.access_expires_at.isoformat() if record.access_expires_at else None,
                    record.refresh_token_enc,
                    record.authorized_at.isoformat(),
                    record.grant_expires_at.isoformat() if record.grant_expires_at else None,
                    record.generation,
                    record.status,
                    1 if record.signed_in else 0,
                    record.updated_at.isoformat(),
                ),
            )
            conn.execute("COMMIT")

    def get_connection(self, conn_key: str) -> StoredOAuthConnection | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT conn_key, server_id, user_id, issuer, client_id, token_endpoint,
                       revocation_endpoint, resource, scopes, remote_principal, remote_display_name,
                       access_token_enc, access_expires_at, refresh_token_enc,
                       authorized_at, grant_expires_at, generation, status, signed_in, updated_at
                FROM oauth_connections WHERE conn_key = ?
                """,
                (conn_key,),
            ).fetchone()
            return self._row_to_conn(row) if row is not None else None

    def list_connections(self, user_id: str) -> list[StoredOAuthConnection]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT conn_key, server_id, user_id, issuer, client_id, token_endpoint,
                       revocation_endpoint, resource, scopes, remote_principal, remote_display_name,
                       access_token_enc, access_expires_at, refresh_token_enc,
                       authorized_at, grant_expires_at, generation, status, signed_in, updated_at
                FROM oauth_connections WHERE user_id = ?
                """,
                (user_id,),
            ).fetchall()
            return [self._row_to_conn(r) for r in rows]

    def update_tokens(
        self,
        conn_key: str,
        *,
        access_token_enc: str,
        access_expires_at: dt.datetime,
        refresh_token_enc: str | None,
        generation: int,
        updated_at: dt.datetime,
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE oauth_connections
                SET access_token_enc = ?, access_expires_at = ?, refresh_token_enc = ?,
                    generation = ?, status = 'active', updated_at = ?
                WHERE conn_key = ?
                """,
                (
                    access_token_enc,
                    access_expires_at.isoformat(),
                    refresh_token_enc,
                    generation,
                    updated_at.isoformat(),
                    conn_key,
                ),
            )
            conn.execute("COMMIT")

    def mark_status(
        self,
        conn_key: str,
        status: t.Literal["active", "revoked", "expired"],
        *,
        clear_tokens: bool = False,
        updated_at: dt.datetime | None = None,
    ) -> None:
        when = (_utc_now() if updated_at is None else updated_at).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if clear_tokens:
                conn.execute(
                    """
                    UPDATE oauth_connections
                    SET status = ?, access_token_enc = NULL, refresh_token_enc = NULL,
                        updated_at = ?
                    WHERE conn_key = ?
                    """,
                    (status, when, conn_key),
                )
            else:
                conn.execute(
                    "UPDATE oauth_connections SET status = ?, updated_at = ? WHERE conn_key = ?",
                    (status, when, conn_key),
                )
            conn.execute("COMMIT")

    def delete_connection(self, conn_key: str) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("DELETE FROM oauth_connections WHERE conn_key = ?", (conn_key,))
            conn.execute("COMMIT")
            return bool(cur.rowcount)


@dataclass(frozen=True)
class _HTTPResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> t.Any:
        return json.loads(self.body.decode("utf-8"))


async def _default_http_request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    data: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_REFRESH_TIMEOUT_SECONDS,
    http_client: t.Any = None,
) -> _HTTPResponse:
    """Perform an async HTTP request using *http_client*, ``httpx`` (if installed) or Tornado."""
    req_headers = dict(headers or {})
    if http_client is not None:
        resp = await http_client.request(
            method, url, headers=req_headers, data=data, timeout=timeout
        )
        return _HTTPResponse(
            status_code=int(resp.status_code),
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=bytes(resp.content),
        )

    for mod_name in ("httpx2", "httpx"):
        try:
            http_mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        async with http_mod.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            resp = await client.request(method, url, headers=req_headers, data=data)
            return _HTTPResponse(
                status_code=int(resp.status_code),
                headers={k.lower(): v for k, v in resp.headers.items()},
                body=bytes(resp.content),
            )

    from tornado.httpclient import AsyncHTTPClient, HTTPRequest

    body_bytes: bytes | None = None
    if data is not None:
        body_bytes = urlencode(data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    client = AsyncHTTPClient()
    req = HTTPRequest(
        url=url,
        method=method,
        headers=req_headers,
        body=body_bytes,
        connect_timeout=timeout,
        request_timeout=timeout,
        follow_redirects=False,
    )
    resp = await client.fetch(req, raise_error=False)
    if resp.code == 599:
        raise OAuthTransientError(f"HTTP request to {url} failed: {resp.error}")
    return _HTTPResponse(
        status_code=int(resp.code),
        headers={k.lower(): v for k, v in resp.headers.items()},
        body=bytes(resp.body or b""),
    )


def _extract_account_identity(payload: t.Any) -> tuple[str | None, str | None]:
    """Extract ``(principal, display_name)`` from a ``/whoami`` JSON response."""
    if not isinstance(payload, Mapping):
        return None, None
    account = payload.get("account") if isinstance(payload.get("account"), Mapping) else payload
    principal = None
    for key in ("principal", "email", "username", "sub", "user", "login", "id"):
        val = account.get(key)
        if isinstance(val, str) and val.strip():
            principal = val.strip()
            break
    display_name = None
    for key in ("display_name", "displayName", "name"):
        val = account.get(key)
        if isinstance(val, str) and val.strip():
            display_name = val.strip()
            break
    return principal, display_name


class OAuthTokenManager:
    """Manages OAuth 2.1 discovery, interactive auth flows, and single-flight token refresh."""

    def __init__(
        self,
        store: BaseOAuthStore,
        *,
        http_client: t.Any = None,
        skew_seconds: float = DEFAULT_REFRESH_SKEW_SECONDS,
        refresh_timeout: float = DEFAULT_REFRESH_TIMEOUT_SECONDS,
        clock: Callable[[], dt.datetime] = _utc_now,
    ):
        self.store = store
        self._http_client = http_client
        self.skew_seconds = float(skew_seconds)
        self.refresh_timeout = float(refresh_timeout)
        self._clock = clock
        self._discovery_cache: dict[str, tuple[float, OAuthServerMetadata]] = {}

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> _HTTPResponse:
        try:
            return await _default_http_request(
                method,
                url,
                headers=headers,
                data=data,
                timeout=self.refresh_timeout if timeout is None else timeout,
                http_client=self._http_client,
            )
        except OAuthTransientError:
            raise
        except Exception as exc:
            raise OAuthTransientError(f"OAuth HTTP request failed: {error_text(exc)}") from exc

    def clear_discovery_cache(self) -> None:
        """Clear cached OAuth server metadata."""
        self._discovery_cache.clear()

    async def discover(self, resource_url: str, *, force: bool = False) -> OAuthServerMetadata:
        """Discover RFC 9728 protected-resource and RFC 8414 authorization-server metadata."""
        if not force:
            cached = self._discovery_cache.get(resource_url)
            if cached is not None and (time.monotonic() - cached[0]) < _DISCOVERY_TTL_SECONDS:
                return cached[1]

        resource_origin = url_origin(resource_url)
        base = origin_base_url(resource_url)
        if resource_origin is None or base is None:
            raise OAuthError(f"Invalid MCP resource URL: {resource_url!r}.")
        allow_loopback = _is_loopback_host(resource_origin[1])
        if not _is_allowed_oauth_endpoint(resource_url, allow_loopback=allow_loopback):
            raise OAuthError(
                f"MCP resource URL {resource_url!r} must use https:// (or loopback http://)."
            )
        parsed = urlsplit(resource_url.strip())
        resource_path = parsed.path.rstrip("/")

        # 1. RFC 9728 Protected Resource Metadata (path-aware first, then root).
        prm_candidates = [f"{base}/.well-known/oauth-protected-resource{resource_path}"]
        if resource_path:
            prm_candidates.append(f"{base}/.well-known/oauth-protected-resource")

        prm: dict[str, t.Any] | None = None
        for url in prm_candidates:
            resp = await self._request("GET", url, headers={"Accept": "application/json"})
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise OAuthError(
                        f"Invalid protected-resource metadata JSON from {url}."
                    ) from exc
                if isinstance(data, Mapping):
                    prm = dict(data)
                    break

        auth_server_url = base
        resource_id: str | None = resource_url
        prm_scopes: tuple[str, ...] = ()
        if prm is not None:
            servers = prm.get("authorization_servers")
            if isinstance(servers, list) and servers and isinstance(servers[0], str):
                auth_server_url = servers[0].strip()
            if "resource" in prm and prm["resource"] is not None:
                if not isinstance(prm["resource"], str) or not prm["resource"].strip():
                    raise OAuthError(
                        "Protected-resource metadata `resource` must be a URL string."
                    )
                prm_res = prm["resource"].strip()
                prm_res_origin = url_origin(prm_res)
                prm_res_path = urlsplit(prm_res).path.rstrip("/")
                if prm_res_origin != resource_origin or prm_res_path != resource_path:
                    raise OAuthError(
                        f"Protected-resource metadata resource {prm_res!r} does not match "
                        f"{resource_url!r}."
                    )
                resource_id = prm_res
            if isinstance(prm.get("scopes_supported"), list):
                prm_scopes = tuple(str(s) for s in prm["scopes_supported"] if isinstance(s, str))

        # 2. RFC 8414 Authorization Server Metadata (with OpenID fallback).
        if not _is_allowed_oauth_endpoint(auth_server_url, allow_loopback=allow_loopback):
            raise OAuthError(
                f"Invalid authorization server URL {auth_server_url!r}: must use https://"
                + (" (or loopback http://)." if allow_loopback else " on a non-loopback host.")
            )
        auth_base = origin_base_url(auth_server_url)
        if auth_base is None:
            raise OAuthError(f"Invalid authorization server URL: {auth_server_url!r}.")
        auth_path = urlsplit(auth_server_url).path.rstrip("/")
        asm_candidates = [f"{auth_base}/.well-known/oauth-authorization-server{auth_path}"]
        if auth_path:
            asm_candidates.append(f"{auth_base}{auth_path}/.well-known/openid-configuration")
        else:
            asm_candidates.append(f"{auth_base}/.well-known/openid-configuration")

        asm: dict[str, t.Any] | None = None
        for url in asm_candidates:
            resp = await self._request("GET", url, headers={"Accept": "application/json"})
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise OAuthError(
                        f"Invalid authorization-server metadata JSON from {url}."
                    ) from exc
                if isinstance(data, Mapping):
                    asm = dict(data)
                    break

        if asm is None:
            raise OAuthError(
                f"Could not discover OAuth 2.1 authorization server metadata for {resource_url}."
            )

        issuer = str(asm.get("issuer") or "").strip()
        if not issuer:
            raise OAuthError("Authorization server metadata is missing `issuer`.")
        if issuer.rstrip("/") != auth_server_url.rstrip("/"):
            raise OAuthError(
                f"Authorization server metadata issuer {issuer!r} does not match {auth_server_url!r}."
            )

        auth_endpoint = str(asm.get("authorization_endpoint") or "").strip()
        token_endpoint = str(asm.get("token_endpoint") or "").strip()
        if not _is_allowed_oauth_endpoint(
            auth_endpoint, allow_loopback=allow_loopback
        ) or not _is_allowed_oauth_endpoint(token_endpoint, allow_loopback=allow_loopback):
            raise OAuthError(
                "Authorization server metadata endpoints must use https://"
                + (" (or loopback http://)." if allow_loopback else " on a non-loopback host.")
            )
        revocation_raw = asm.get("revocation_endpoint")
        revocation_endpoint = (
            str(revocation_raw).strip()
            if isinstance(revocation_raw, str)
            and _is_allowed_oauth_endpoint(revocation_raw, allow_loopback=allow_loopback)
            else None
        )

        raw_methods = asm.get("code_challenge_methods_supported")
        if isinstance(raw_methods, list) and raw_methods:
            methods = tuple(str(m) for m in raw_methods if isinstance(m, str))
            if "S256" not in methods:
                raise OAuthError("Authorization server does not support PKCE S256.")
        else:
            methods = ("S256",)

        asm_scopes = (
            tuple(str(s) for s in asm["scopes_supported"] if isinstance(s, str))
            if isinstance(asm.get("scopes_supported"), list)
            else prm_scopes
        )

        meta = OAuthServerMetadata(
            issuer=issuer,
            authorization_endpoint=auth_endpoint,
            token_endpoint=token_endpoint,
            revocation_endpoint=revocation_endpoint,
            resource=resource_id,
            scopes_supported=asm_scopes,
            code_challenge_methods_supported=methods,
            iss_parameter_supported=bool(
                asm.get("authorization_response_iss_parameter_supported")
            ),
            client_id_metadata_document_supported=bool(
                asm.get("client_id_metadata_document_supported")
            ),
        )
        self._discovery_cache[resource_url] = (time.monotonic(), meta)
        return meta

    def resolve_client_id(
        self,
        config: MCPServerConfig,
        *,
        public_base_url: str | None = None,
        url_prefix: str = "",
    ) -> str:
        """Resolve the CIMD ``client_id`` URL for *config*."""
        if config.auth is not None and config.auth.client_id_url:
            return config.auth.client_id_url
        if public_base_url:
            origin = url_origin(public_base_url)
            if origin is not None and origin[0] == "https":
                base = origin_base_url(public_base_url)
                clean_prefix = ("/" + url_prefix.strip("/")) if url_prefix.strip("/") else ""
                return f"{base}{clean_prefix}/oauth/client.json"
        raise OAuthError(
            "OAuth client_id_url is not configured and this server does not have an HTTPS "
            "public URL to self-host /oauth/client.json. Set `auth.client_id_url` in "
            "flowdash.yaml (or configure an HTTPS delivery.base_url)."
        )

    async def start_authorization(
        self,
        config: MCPServerConfig,
        *,
        user_id: str,
        redirect_uri: str,
        public_base_url: str | None = None,
        url_prefix: str = "",
        return_to: str = "/admin/mcp",
        extra_scopes: Sequence[str] = (),
        signed_in: bool = False,
        is_local: bool = False,
    ) -> tuple[str, str]:
        """Start an OAuth 2.1 PKCE S256 authorization flow.

        Returns ``(authorization_url, cookie_nonce)``. The caller sets
        *cookie_nonce* as an HttpOnly ``SameSite=Lax`` cookie and redirects the
        browser to *authorization_url*.
        """
        if not config.is_oauth or config.auth is None:
            raise OAuthError(f"MCP server {config.name!r} is not configured for OAuth.")
        if not config.url:
            raise OAuthError(f"MCP server {config.name!r} has no URL.")
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if blocked is not None:
            raise OAuthStorageBlockedError(blocked)

        client_id = self.resolve_client_id(
            config, public_base_url=public_base_url, url_prefix=url_prefix
        )
        metadata = await self.discover(config.url)

        requested_extra = [s.strip() for s in extra_scopes if isinstance(s, str) and s.strip()]
        if requested_extra:
            allowed_scopes = set(config.auth.scopes) | set(config.auth.extra_scopes_on_demand)
            disallowed = sorted(set(requested_extra) - allowed_scopes)
            if disallowed:
                raise OAuthError(
                    f"Requested OAuth scope(s) {', '.join(disallowed)} are not allowed for "
                    f"{config.name!r}."
                )
        scopes = tuple(dict.fromkeys([*config.auth.scopes, *requested_extra]))
        verifier = generate_pkce_verifier()
        challenge = pkce_s256_challenge(verifier)
        state = secrets.token_urlsafe(32)
        cookie_nonce = secrets.token_urlsafe(32)
        now = self._clock()

        state_record = StoredOAuthState(
            state_hash=hash_token(state),
            user_id=user_id,
            server_id=config.name,
            mode=config.auth.mode,
            scopes=scopes,
            code_verifier_enc=_encode_secret_json(verifier, signed_in=signed_in),
            redirect_uri=redirect_uri,
            expected_issuer=metadata.issuer,
            iss_required=metadata.iss_parameter_supported,
            client_id=client_id,
            token_endpoint=metadata.token_endpoint,
            revocation_endpoint=metadata.revocation_endpoint,
            resource=metadata.resource,
            return_to=safe_return_to(return_to),
            nonce_cookie_hash=hash_token(cookie_nonce),
            whoami_url=config.auth.whoami_url,
            grant_lifetime_days=config.auth.grant_lifetime_days,
            signed_in=signed_in,
            expires_at=now + dt.timedelta(seconds=OAUTH_STATE_TTL_SECONDS),
        )
        await asyncio.to_thread(self.store.purge_expired_states, now)
        await asyncio.to_thread(self.store.save_state, state_record)

        params: dict[str, str] = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if scopes:
            params["scope"] = " ".join(scopes)
        if metadata.resource:
            params["resource"] = metadata.resource

        sep = "&" if "?" in metadata.authorization_endpoint else "?"
        authorize_url = f"{metadata.authorization_endpoint}{sep}{urlencode(params)}"
        return authorize_url, cookie_nonce

    async def finish_authorization(
        self,
        *,
        state: str,
        code: str,
        iss: str | None,
        user_id: str,
        cookie_nonce: str | None,
        signed_in: bool = False,
        is_local: bool = False,
        is_admin: bool = False,
    ) -> tuple[OAuthConnectionInfo, str]:
        """Validate the callback, exchange *code* with PKCE verifier, and store encrypted tokens."""
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if blocked is not None:
            raise OAuthStorageBlockedError(blocked)
        if not state or not code:
            raise OAuthError("Missing OAuth callback `state` or `code`.")

        record = await asyncio.to_thread(self.store.consume_state, hash_token(state))
        if record is None:
            raise OAuthError("Unknown or already used OAuth state.")
        now = self._clock()
        if now >= record.expires_at:
            raise OAuthError("OAuth authorization state has expired; try connecting again.")
        if not cookie_nonce or not hmac.compare_digest(
            hash_token(cookie_nonce), record.nonce_cookie_hash
        ):
            raise OAuthError("OAuth callback binding cookie is missing or does not match.")
        if user_id != record.user_id:
            raise OAuthError(
                "OAuth callback user does not match the session that started sign-in."
            )
        if record.mode == "shared" and not is_admin:
            raise OAuthError("Only an administrator may connect a shared OAuth MCP server.")
        if iss is not None:
            if iss != record.expected_issuer:
                raise OAuthError(
                    f"OAuth callback issuer {iss!r} does not match expected {record.expected_issuer!r}."
                )
        elif record.iss_required:
            raise OAuthError("OAuth callback is missing required `iss` parameter.")

        try:
            verifier = _decode_secret_json(record.code_verifier_enc)
        except SecretError as exc:
            raise OAuthError(f"Could not decrypt PKCE verifier: {exc}") from exc
        if not verifier:
            raise OAuthError("Stored PKCE verifier is empty.")

        form_data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": record.redirect_uri,
            "client_id": record.client_id,
            "code_verifier": verifier,
        }
        if record.resource:
            form_data["resource"] = record.resource

        resp = await self._request(
            "POST",
            record.token_endpoint,
            headers={"Accept": "application/json"},
            data=form_data,
        )
        if resp.status_code != 200:
            err_code = ""
            try:
                err_data = resp.json()
                if isinstance(err_data, Mapping):
                    err_code = str(err_data.get("error") or "")
            except ValueError:
                pass
            suffix = f" ({err_code})" if err_code else ""
            raise OAuthError(f"OAuth token exchange failed with HTTP {resp.status_code}{suffix}.")

        try:
            token_data = resp.json()
        except ValueError as exc:
            raise OAuthError("OAuth token endpoint returned invalid JSON.") from exc
        if not isinstance(token_data, Mapping) or not token_data.get("access_token"):
            raise OAuthError("OAuth token endpoint response did not include `access_token`.")

        access_token = str(token_data["access_token"])
        refresh_token_raw = token_data.get("refresh_token")
        refresh_token = str(refresh_token_raw) if refresh_token_raw else None
        expires_in = token_data.get("expires_in")
        try:
            ttl = float(expires_in) if expires_in is not None else DEFAULT_ACCESS_TTL_SECONDS
            if ttl <= 0:
                ttl = DEFAULT_ACCESS_TTL_SECONDS
        except (TypeError, ValueError):
            ttl = DEFAULT_ACCESS_TTL_SECONDS

        granted_scope_raw = token_data.get("scope")
        if isinstance(granted_scope_raw, str) and granted_scope_raw.strip():
            granted_scopes = tuple(s for s in granted_scope_raw.split() if s)
        else:
            granted_scopes = record.scopes

        # Best-effort account lookup via whoami endpoint (never exposes token or blocks flow).
        principal: str | None = None
        display_name: str | None = None
        if record.whoami_url:
            try:
                who_resp = await self._request(
                    "GET",
                    record.whoami_url,
                    headers={
                        "Accept": "application/json",
                        "Authorization": f"Bearer {access_token}",
                    },
                    timeout=5.0,
                )
                if who_resp.status_code == 200:
                    principal, display_name = _extract_account_identity(who_resp.json())
            except Exception as exc:
                logger.debug(
                    "OAuth whoami lookup failed for %r: %s", record.server_id, error_text(exc)
                )

        stored_user = SHARED_USER_KEY if record.mode == "shared" else user_id
        conn_key = oauth_conn_key(record.server_id, stored_user)
        now = self._clock()
        grant_expires_at = (
            now + dt.timedelta(days=record.grant_lifetime_days)
            if record.grant_lifetime_days is not None
            else None
        )
        conn_record = StoredOAuthConnection(
            conn_key=conn_key,
            server_id=record.server_id,
            user_id=stored_user,
            issuer=record.expected_issuer,
            client_id=record.client_id,
            token_endpoint=record.token_endpoint,
            revocation_endpoint=record.revocation_endpoint,
            resource=record.resource,
            scopes=granted_scopes,
            remote_principal=principal,
            remote_display_name=display_name,
            access_token_enc=_encode_secret_json(access_token, signed_in=signed_in),
            access_expires_at=now + dt.timedelta(seconds=ttl),
            refresh_token_enc=(
                _encode_secret_json(refresh_token, signed_in=signed_in) if refresh_token else None
            ),
            authorized_at=now,
            grant_expires_at=grant_expires_at,
            generation=1,
            status="active",
            signed_in=signed_in,
            updated_at=now,
        )
        async with self.store.refresh_lock(conn_key):
            existing = await asyncio.to_thread(self.store.get_connection, conn_key)
            next_generation = (existing.generation + 1) if existing is not None else 1
            conn_record = replace(conn_record, generation=next_generation)
            await asyncio.to_thread(self.store.save_connection, conn_record)

        return conn_record.to_info(), record.return_to

    def connection_info(self, server_id: str, user_id: str) -> OAuthConnectionInfo | None:
        """Return non-secret connection status for *(server_id, user_id)*, or None."""
        record = self.store.get_connection(oauth_conn_key(server_id, user_id))
        return record.to_info() if record is not None else None

    def list_connections(self, user_id: str) -> list[OAuthConnectionInfo]:
        """Return all stored connections for *user_id*."""
        return [rec.to_info() for rec in self.store.list_connections(user_id)]

    async def get_access_token(
        self,
        server_id: str,
        user_id: str,
        *,
        force_after_generation: int | None = None,
        expected_url: str | None = None,
    ) -> TokenLease:
        """Return a valid access token lease, performing single-flight refresh if needed.

        Holds a per-connection lock across threads and OS processes during the
        refresh HTTP request and re-reads the store after acquiring the lock, so
        rotating refresh tokens are never replayed.
        """
        conn_key = oauth_conn_key(server_id, user_id)
        now = self._clock()
        record = await asyncio.to_thread(self.store.get_connection, conn_key)
        if record is None:
            raise OAuthReauthRequired(
                f"Connect {server_id} to use its tools.", reason="not_connected"
            )
        self._check_origin_match(record, expected_url)
        if record.status == "revoked":
            raise OAuthReauthRequired(
                f"{record.server_id} authorization was revoked; reconnect to continue.",
                reason="revoked",
            )
        if record.status == "expired":
            raise OAuthReauthRequired(
                f"{record.server_id} authorization expired; reconnect to continue.",
                reason="expired",
            )

        grant_expired = record.grant_expires_at is not None and now >= record.grant_expires_at
        if not grant_expired:
            needs_refresh = self._needs_refresh(record, now, force_after_generation)
            if not needs_refresh and record.access_token_enc is not None:
                try:
                    token = _decode_secret_json(record.access_token_enc)
                except SecretError as exc:
                    raise OAuthReauthRequired(
                        f"Stored token for {server_id} cannot be decrypted: {exc}",
                        reason="revoked",
                    ) from exc
                if token:
                    return TokenLease(
                        access_token=token,
                        expires_at=record.access_expires_at or (now + dt.timedelta(seconds=60)),
                        generation=record.generation,
                    )

        async with self.store.refresh_lock(conn_key):
            now = self._clock()
            record = await asyncio.to_thread(self.store.get_connection, conn_key)
            if record is None:
                raise OAuthReauthRequired(
                    f"Connect {server_id} to use its tools.", reason="not_connected"
                )
            self._check_origin_match(record, expected_url)
            await self._check_usable(record, now)

            # Double-check after acquiring lock: another thread or process may have refreshed.
            if (
                not self._needs_refresh(record, now, force_after_generation)
                and record.access_token_enc
            ):
                try:
                    token = _decode_secret_json(record.access_token_enc)
                except SecretError as exc:
                    raise OAuthReauthRequired(
                        f"Stored token for {server_id} cannot be decrypted: {exc}",
                        reason="revoked",
                    ) from exc
                if token:
                    return TokenLease(
                        access_token=token,
                        expires_at=record.access_expires_at or (now + dt.timedelta(seconds=60)),
                        generation=record.generation,
                    )

            if not record.refresh_token_enc:
                await asyncio.to_thread(
                    self.store.mark_status, conn_key, "expired", clear_tokens=True, updated_at=now
                )
                raise OAuthReauthRequired(
                    f"{server_id} authorization expired (no refresh token); reconnect to continue.",
                    reason="expired",
                )
            try:
                refresh_token = _decode_secret_json(record.refresh_token_enc)
            except SecretError as exc:
                raise OAuthReauthRequired(
                    f"Stored refresh token for {server_id} cannot be decrypted: {exc}",
                    reason="revoked",
                ) from exc
            if not refresh_token:
                await asyncio.to_thread(
                    self.store.mark_status, conn_key, "expired", clear_tokens=True, updated_at=now
                )
                raise OAuthReauthRequired(
                    f"{server_id} authorization expired; reconnect to continue.",
                    reason="expired",
                )

            form_data: dict[str, str] = {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": record.client_id,
            }
            if record.resource:
                form_data["resource"] = record.resource

            resp = await self._request(
                "POST",
                record.token_endpoint,
                headers={"Accept": "application/json"},
                data=form_data,
                timeout=self.refresh_timeout,
            )

            if resp.status_code in (400, 401):
                err_code = ""
                try:
                    err_body = resp.json()
                    if isinstance(err_body, Mapping):
                        err_code = str(err_body.get("error") or "")
                except ValueError:
                    pass
                if resp.status_code == 401 or err_code in ("invalid_grant", "invalid_token", ""):
                    await asyncio.to_thread(
                        self.store.mark_status,
                        conn_key,
                        "revoked",
                        clear_tokens=True,
                        updated_at=self._clock(),
                    )
                    raise OAuthReauthRequired(
                        f"{server_id} authorization was revoked or expired; reconnect to continue.",
                        reason="revoked",
                    )
                raise OAuthTransientError(
                    f"OAuth token refresh returned HTTP {resp.status_code} ({err_code})."
                )

            if resp.status_code >= 500 or resp.status_code != 200:
                raise OAuthTransientError(
                    f"OAuth token refresh failed transiently with HTTP {resp.status_code}."
                )

            try:
                token_data = resp.json()
            except ValueError as exc:
                raise OAuthTransientError("OAuth refresh response was not valid JSON.") from exc
            if not isinstance(token_data, Mapping) or not token_data.get("access_token"):
                raise OAuthTransientError("OAuth refresh response omitted `access_token`.")

            new_access = str(token_data["access_token"])
            new_refresh = str(token_data.get("refresh_token") or refresh_token)
            expires_in = token_data.get("expires_in")
            try:
                ttl = float(expires_in) if expires_in is not None else DEFAULT_ACCESS_TTL_SECONDS
                if ttl <= 0:
                    ttl = DEFAULT_ACCESS_TTL_SECONDS
            except (TypeError, ValueError):
                ttl = DEFAULT_ACCESS_TTL_SECONDS

            commit_now = self._clock()
            new_exp = commit_now + dt.timedelta(seconds=ttl)
            new_gen = record.generation + 1
            try:
                new_access_enc = _encode_secret_json(new_access, signed_in=record.signed_in)
                new_refresh_enc = _encode_secret_json(new_refresh, signed_in=record.signed_in)
            except SecretError as exc:
                raise OAuthStorageBlockedError(str(exc)) from exc

            # Commit atomically BEFORE releasing the lock.
            await asyncio.to_thread(
                self.store.update_tokens,
                conn_key,
                access_token_enc=new_access_enc,
                access_expires_at=new_exp,
                refresh_token_enc=new_refresh_enc,
                generation=new_gen,
                updated_at=commit_now,
            )
            return TokenLease(access_token=new_access, expires_at=new_exp, generation=new_gen)

    @staticmethod
    def _check_origin_match(record: StoredOAuthConnection, expected_url: str | None) -> None:
        if expected_url is None:
            return
        expected_origin = url_origin(expected_url)
        stored_origin = url_origin(record.resource)
        if expected_origin is None or stored_origin is None or stored_origin != expected_origin:
            raise OAuthReauthRequired(
                f"{record.server_id} server URL changed; reconnect to authorize the new server.",
                reason="not_connected",
            )

    async def _check_usable(self, record: StoredOAuthConnection, now: dt.datetime) -> None:
        if record.status == "revoked":
            raise OAuthReauthRequired(
                f"{record.server_id} authorization was revoked; reconnect to continue.",
                reason="revoked",
            )
        if record.status == "expired" or (
            record.grant_expires_at is not None and now >= record.grant_expires_at
        ):
            if record.status != "expired":
                await asyncio.to_thread(
                    self.store.mark_status,
                    record.conn_key,
                    "expired",
                    clear_tokens=True,
                    updated_at=now,
                )
            raise OAuthReauthRequired(
                f"{record.server_id} authorization expired; reconnect to continue.",
                reason="expired",
            )

    def _needs_refresh(
        self,
        record: StoredOAuthConnection,
        now: dt.datetime,
        force_after_generation: int | None,
    ) -> bool:
        if force_after_generation is not None and record.generation <= force_after_generation:
            return True
        if record.access_token_enc is None or record.access_expires_at is None:
            return True
        return now >= (record.access_expires_at - dt.timedelta(seconds=self.skew_seconds))

    async def disconnect(self, server_id: str, user_id: str) -> bool:
        """Revoke the remote token best-effort and delete the local connection row."""
        conn_key = oauth_conn_key(server_id, user_id)
        async with self.store.refresh_lock(conn_key):
            record = await asyncio.to_thread(self.store.get_connection, conn_key)
            if record is None:
                return False
            if record.revocation_endpoint:
                token_to_revoke: str | None = None
                for enc in (record.refresh_token_enc, record.access_token_enc):
                    if enc:
                        try:
                            token_to_revoke = _decode_secret_json(enc)
                        except SecretError:
                            token_to_revoke = None
                        if token_to_revoke:
                            break
                if token_to_revoke:
                    try:
                        await self._request(
                            "POST",
                            record.revocation_endpoint,
                            data={"token": token_to_revoke, "client_id": record.client_id},
                            timeout=5.0,
                        )
                    except Exception as exc:
                        logger.debug(
                            "Ignoring revocation error for %r: %s",
                            server_id,
                            error_text(exc),
                        )
            return await asyncio.to_thread(self.store.delete_connection, conn_key)


_AUTH_BASES: list[type] = []
for _http_mod_name in ("httpx2", "httpx"):
    try:
        _http_mod = importlib.import_module(_http_mod_name)
        _auth_cls = getattr(_http_mod, "Auth", None)
        if isinstance(_auth_cls, type) and _auth_cls not in _AUTH_BASES:
            _AUTH_BASES.append(_auth_cls)
    except ImportError:
        pass

_AuthBase: tuple[type, ...] = tuple(_AUTH_BASES) or (object,)


class SingleFlightOAuthAuth(*_AuthBase):  # type: ignore[misc]
    """``httpx`` / ``httpx2`` ``Auth`` adapter injecting Bearer tokens and coalescing 401 refreshes."""

    def __init__(
        self,
        manager: OAuthTokenManager,
        server_id: str,
        user_id: str,
        *,
        expected_url: str | None = None,
    ):
        self.manager = manager
        self.server_id = server_id
        self.user_id = user_id
        self.expected_url = expected_url

    def _target_url(self, request: t.Any) -> str | None:
        req_url = str(getattr(request, "url", "") or "").strip() or None
        if self.expected_url is not None and req_url is not None:
            if url_origin(req_url) != url_origin(self.expected_url):
                raise OAuthReauthRequired(
                    f"{self.server_id} request origin does not match configured server URL.",
                    reason="not_connected",
                )
        return req_url or self.expected_url

    async def async_auth_flow(self, request: t.Any):
        """Attach a valid Bearer token; on 401 coalesce a single refresh and retry once."""
        target_url = self._target_url(request)
        lease = await self.manager.get_access_token(
            self.server_id, self.user_id, expected_url=target_url
        )
        request.headers["Authorization"] = f"Bearer {lease.access_token}"
        response = yield request
        if response.status_code == 401:
            lease2 = await self.manager.get_access_token(
                self.server_id,
                self.user_id,
                force_after_generation=lease.generation,
                expected_url=target_url,
            )
            request.headers["Authorization"] = f"Bearer {lease2.access_token}"
            yield request


_MANAGERS: dict[str, OAuthTokenManager] = {}
_MANAGERS_LOCK = threading.Lock()


def oauth_manager_for(
    directory: str | Path | None,
    *,
    store: BaseOAuthStore | None = None,
) -> OAuthTokenManager:
    """Return a process-shared :class:`OAuthTokenManager` for *directory* or *store*."""
    if store is not None:
        with _MANAGERS_LOCK:
            mgr = getattr(store, "_oauth_manager", None)
            if isinstance(mgr, OAuthTokenManager):
                return mgr
            mgr = OAuthTokenManager(store)
            try:
                store._oauth_manager = mgr  # type: ignore[attr-defined]
            except (AttributeError, TypeError):
                pass
            return mgr
    if directory is None:
        raise OAuthError(
            "Cannot create an OAuth token store without a project directory or database."
        )
    db_path = Path(directory).resolve() / ".flowdash" / OAUTH_DB_NAME
    key = f"sqlite:{db_path}"
    with _MANAGERS_LOCK:
        mgr = _MANAGERS.get(key)
        if mgr is None:
            mgr = OAuthTokenManager(SQLiteOAuthStore(db_path))
            _MANAGERS[key] = mgr
        return mgr


__all__ = [
    "DEFAULT_ACCESS_TTL_SECONDS",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_REFRESH_SKEW_SECONDS",
    "DEFAULT_REFRESH_TIMEOUT_SECONDS",
    "EXPIRY_WARNING_DAYS",
    "OAUTH_DB_NAME",
    "OAUTH_STATE_COOKIE",
    "OAUTH_STATE_TTL_SECONDS",
    "SHARED_USER_KEY",
    "BaseOAuthStore",
    "OAuthConnectionInfo",
    "OAuthError",
    "OAuthReauthRequired",
    "OAuthServerMetadata",
    "OAuthStorageBlockedError",
    "OAuthTokenManager",
    "OAuthTransientError",
    "SQLiteOAuthStore",
    "SingleFlightOAuthAuth",
    "StoredOAuthConnection",
    "StoredOAuthState",
    "TokenLease",
    "build_client_metadata",
    "generate_pkce_verifier",
    "hash_token",
    "oauth_conn_key",
    "oauth_manager_for",
    "oauth_storage_blocked",
    "oauth_user_key",
    "pkce_s256_challenge",
    "safe_return_to",
    "session_url_prefix",
]
