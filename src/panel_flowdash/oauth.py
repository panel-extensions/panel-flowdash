"""Per-user OAuth 2.1 for HTTP MCP servers, built on the MCP SDK's OAuth client.

Connecting (the routes in :mod:`panel_flowdash.oauth_routes`) discovers the
server's authorization server, sends the browser there with PKCE S256 and a
Client ID Metadata Document as the client id, and exchanges the code it comes
back with, all through the SDK's helpers (:mod:`panel_flowdash.oauth_client`).
An agent run then hands the MCP transport the SDK's ``OAuthClientProvider``
for the stored connection, which refreshes the tokens once across threads and
processes and never starts an authorization itself.

Connections live in the ``oauth`` table of FlowDash's database: the configured
one, or ``.flowdash/oauth.db`` in the project. Tokens are encrypted with
:mod:`panel_flowdash.secret_store`.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import threading
import time
import typing as t
import uuid
import weakref
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from panel_flowdash.auth import Identity
from panel_flowdash.mcp import MCPServerConfig, origin_base_url, url_origin
from panel_flowdash.secret_store import (
    SecretError,
    encrypt_secret,
    resolve_secret,
    storage_blocked,
)

if t.TYPE_CHECKING:
    from panel_flowdash.sql_store import SQLOAuthStore

logger = logging.getLogger(__name__)

SHARED_USER_KEY = "__shared__"
OAUTH_DB_NAME = "oauth.db"
OAUTH_STATE_COOKIE = "fd_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600.0
EXPIRY_WARNING_DAYS = 7.0
#: Refresh this long before the access token expires.
REFRESH_SKEW_SECONDS = 60.0
#: A refresh request gives up after this long, well within the lease.
REFRESH_TIMEOUT_SECONDS = 15.0
#: How long a process holds a connection's refresh lease before others may take it.
LEASE_SECONDS = 60.0

_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
_LOOP_LOCKS_GUARD = threading.Lock()


class OAuthError(RuntimeError):
    """An OAuth authorization could not be started, completed or used."""


class OAuthStorageBlockedError(OAuthError):
    """Tokens may not be stored here (no sign-in on a shared server, or no secret key)."""


class OAuthReauthRequired(OAuthError):
    """The connection is missing, expired or revoked: the user has to connect again."""

    def __init__(self, message: str, *, reason: str = "not_connected"):
        super().__init__(message)
        self.reason = reason


class OAuthTransientError(OAuthError):
    """A refresh failed for a reason that may pass; the stored grant is kept."""


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _time(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value) if value else None


def oauth_storage_blocked(*, signed_in: bool, is_local: bool = False) -> str | None:
    """Return why OAuth tokens cannot be stored for this session, or None.

    Without sign-in only a localhost session may connect; otherwise
    :func:`panel_flowdash.secret_store.storage_blocked` decides.
    """
    if not signed_in and not is_local:
        return (
            "Per-user OAuth requires user sign-in on a non-localhost server. "
            "Enable Panel sign-in and set FLOWDASH_SECRET_KEY, or run on localhost."
        )
    return storage_blocked(signed_in=signed_in)


def oauth_user_key(config: MCPServerConfig, identity: Identity | None) -> str | None:
    """Return whose connection *config* uses for *identity*: ``__shared__`` in shared mode."""
    if config.auth is None:
        return None
    if config.auth.mode == "shared":
        return SHARED_USER_KEY
    return identity.user if identity is not None and identity.user else None


def hash_token(value: str) -> str:
    """Return the SHA-256 hex digest under which a state or cookie nonce is looked up."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def safe_return_to(path: str | None, default: str = "/admin/mcp") -> str:
    """Return *path* if it is a same-site relative path, else *default*."""
    if not isinstance(path, str):
        return default
    cleaned = path.strip()
    if not cleaned.startswith("/") or cleaned.startswith("//") or "\\" in cleaned:
        return default
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return default
    parsed = urlsplit(cleaned)
    return default if parsed.scheme or parsed.netloc else cleaned


def _clean_prefix(prefix: str | None) -> str:
    stripped = (prefix or "").strip().strip("/")
    return f"/{stripped}" if stripped else ""


def build_client_metadata(
    origin: str, *, client_name: str = "FlowDash", prefix: str = ""
) -> dict[str, t.Any]:
    """Return the Client ID Metadata Document a FlowDash server at *origin* serves."""
    base = origin_base_url(origin)
    if base is None:
        raise ValueError(f"Invalid origin for CIMD metadata: {origin!r}.")
    root = f"{base}{_clean_prefix(prefix)}/oauth"
    return {
        "client_id": f"{root}/client.json",
        "client_name": client_name,
        "redirect_uris": [f"{root}/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def session_url_prefix() -> str:
    """Return the URL prefix the current Panel session is served under (``'/app'``), or ``''``."""

    def clean(value: t.Any) -> str:
        if not isinstance(value, str):
            return ""
        return _clean_prefix(urlsplit(value).path if "://" in value else value)

    try:
        import panel as pn

        base, root = clean(pn.state.base_url), clean(getattr(pn.state, "_base_url", None))
    except Exception:
        return ""
    if root and base != root and not base.startswith(f"{root}/"):
        return f"{root}{base}"
    return base


def _is_loopback_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def allowed_endpoint(url: str | None, *, allow_loopback: bool) -> bool:
    """Whether a server may send tokens to *url*: https, or http on loopback when allowed."""
    origin = url_origin(url)
    if origin is None:
        return False
    scheme, host, _port = origin
    if _is_loopback_host(host):
        return allow_loopback and scheme in ("http", "https")
    return scheme == "https"


def encrypt_json(value: t.Any, *, signed_in: bool) -> dict[str, str]:
    """Encrypt *value* as JSON with the secret store."""
    return encrypt_secret(json.dumps(value), signed_in=signed_in)


def decrypt_json(value: t.Any) -> t.Any:
    """Decrypt what :func:`encrypt_json` returned."""
    try:
        return json.loads(resolve_secret(value) or "null")
    except (SecretError, ValueError) as exc:
        raise OAuthReauthRequired(
            f"The stored OAuth tokens cannot be read ({exc}); reconnect.", reason="revoked"
        ) from exc


@dataclass(frozen=True)
class OAuthConnectionInfo:
    """What the UI shows about one stored connection, without its secrets."""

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

    @classmethod
    def from_record(cls, server: str, user: str, data: Mapping[str, t.Any]) -> OAuthConnectionInfo:
        """Read a ``conn`` document as stored by :class:`OAuthTokenManager`."""
        return cls(
            server_id=server,
            user_id=user,
            status=data.get("status", "active"),
            scopes=tuple(data.get("scopes") or ()),
            remote_principal=data.get("principal"),
            remote_display_name=data.get("display_name"),
            authorized_at=_time(data.get("authorized_at")) or _utc_now(),
            grant_expires_at=_time(data.get("grant_expires_at")),
            access_expires_at=_time(data.get("expires_at")),
            generation=int(data.get("generation", 1)),
            resource=data.get("resource"),
        )

    @property
    def account_label(self) -> str:
        """The remote account, as ``Name (principal)`` when both are known."""
        name, principal = self.remote_display_name, self.remote_principal
        if name and principal and name != principal:
            return f"{name} ({principal})"
        return name or principal or ""

    def days_until_expiry(self, now: dt.datetime | None = None) -> float | None:
        """Days left until the grant expires, or None when it doesn't."""
        if self.grant_expires_at is None:
            return None
        return (self.grant_expires_at - (now or _utc_now())).total_seconds() / 86400.0

    def is_expired(self, now: dt.datetime | None = None) -> bool:
        """Whether the grant has expired."""
        days = self.days_until_expiry(now)
        return self.status == "expired" or (days is not None and days <= 0)

    def expiring_soon(
        self, now: dt.datetime | None = None, *, warning_days: float = EXPIRY_WARNING_DAYS
    ) -> bool:
        """Whether an active grant expires within *warning_days*."""
        days = self.days_until_expiry(now)
        return self.status == "active" and days is not None and 0 < days <= warning_days

    def is_usable(self, now: dt.datetime | None = None) -> bool:
        """Whether the connection is active and its grant has not expired."""
        return self.status == "active" and not self.is_expired(now)


def _loop_lock(key: tuple) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _LOOP_LOCKS_GUARD:
        return _LOOP_LOCKS.setdefault(loop, {}).setdefault(key, asyncio.Lock())


@contextlib.asynccontextmanager
async def single_flight(
    store: SQLOAuthStore, server: str, user: str, *, wait: float = LEASE_SECONDS
) -> AsyncIterator[None]:
    """Hold *server* and *user*'s refresh lease, across coroutines, threads and processes.

    Coroutines on one event loop queue on an ``asyncio.Lock``, so only one of
    them polls the database lease, which no thread ever blocks on: a
    cancelled waiter holds nothing and a cancelled holder releases it.
    """
    async with _loop_lock((id(store), server, user)):
        owner = uuid.uuid4().hex
        deadline = time.monotonic() + wait
        while not await asyncio.to_thread(store.try_lease, server, user, owner, LEASE_SECONDS):
            if time.monotonic() > deadline:
                raise OAuthTransientError(f"Timed out waiting for another refresh of {server}.")
            await asyncio.sleep(0.05)
        try:
            yield
        finally:
            await asyncio.to_thread(store.release_lease, server, user, owner)


class OAuthTokenManager:
    """Connects, disconnects and authenticates OAuth MCP servers against one store."""

    def __init__(self, store: SQLOAuthStore):
        self.store = store

    def connection_info(self, server_id: str, user_id: str) -> OAuthConnectionInfo | None:
        """Return the stored connection of *user_id* to *server_id*, or None."""
        data = self.store.get("conn", server_id, user_id)
        return OAuthConnectionInfo.from_record(server_id, user_id, data) if data else None

    def list_connections(self, user_id: str) -> list[OAuthConnectionInfo]:
        """Return every stored connection of *user_id*."""
        documents = self.store.user_documents("conn", user_id)
        return [OAuthConnectionInfo.from_record(s, user_id, d) for s, d in documents.items()]

    def set_status(self, server_id: str, user_id: str, status: str) -> None:
        """Mark a connection ``revoked`` or ``expired``, forgetting its tokens."""

        def change(data: dict[str, t.Any] | None) -> dict[str, t.Any] | None:
            if data is not None:
                data.update(status=status, secret=None)
            return data

        self.store.update("conn", server_id, user_id, change)

    def usable_record(self, server_id: str, user_id: str, server_url: str) -> dict[str, t.Any]:
        """Return the connection to use for *server_url*, or raise :class:`OAuthReauthRequired`.

        A connection made to another origin is never used, so a changed server
        URL can't receive the old server's tokens.
        """
        data = self.store.get("conn", server_id, user_id)
        if data is None:
            raise OAuthReauthRequired(f"Connect {server_id} to use its tools.")
        if url_origin(data.get("resource")) != url_origin(server_url):
            raise OAuthReauthRequired(
                f"{server_id} server URL changed; reconnect to authorize the new server."
            )
        status = data.get("status")
        expires = _time(data.get("grant_expires_at"))
        if status == "active" and expires is not None and expires <= _utc_now():
            self.set_status(server_id, user_id, "expired")
            status = "expired"
        if status in ("revoked", "expired"):
            raise OAuthReauthRequired(
                f"{server_id} authorization {'was revoked' if status == 'revoked' else 'expired'}; "
                "reconnect to use its tools.",
                reason=status,
            )
        return data

    def auth_for(self, config: MCPServerConfig, user_id: str) -> t.Any:
        """Return the ``httpx2.Auth`` that authenticates *user_id*'s requests to *config*."""
        self.usable_record(config.name, user_id, config.url or "")
        from panel_flowdash.oauth_client import FlowDashOAuthProvider

        return FlowDashOAuthProvider(self, config.name, user_id, config.url or "")

    @staticmethod
    def resolve_client_id(
        config: MCPServerConfig, *, public_base_url: str | None = None, url_prefix: str = ""
    ) -> str:
        """Return the client id: the configured ``client_id_url`` or this server's CIMD URL."""
        if config.auth is not None and config.auth.client_id_url:
            return config.auth.client_id_url
        if public_base_url and (url_origin(public_base_url) or ("",))[0] == "https":
            return build_client_metadata(public_base_url, prefix=url_prefix)["client_id"]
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
        """Start connecting *user_id* to *config*.

        Returns the authorization URL to send the browser to and the nonce to
        set as the binding cookie the callback checks.
        """
        if not config.is_oauth or config.auth is None or not config.url:
            raise OAuthError(f"MCP server {config.name!r} is not configured for OAuth.")
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if blocked is not None:
            raise OAuthStorageBlockedError(blocked)
        client_id = self.resolve_client_id(
            config, public_base_url=public_base_url, url_prefix=url_prefix
        )
        extra = [s.strip() for s in extra_scopes if s.strip()]
        disallowed = sorted(
            set(extra) - set(config.auth.scopes) - set(config.auth.extra_scopes_on_demand)
        )
        if disallowed:
            raise OAuthError(
                f"Requested OAuth scope(s) {', '.join(disallowed)} are not allowed for "
                f"{config.name!r}."
            )
        scopes = list(dict.fromkeys([*config.auth.scopes, *extra]))

        from panel_flowdash import oauth_client

        prm, metadata = await oauth_client.discover(config.url)
        pkce = oauth_client.PKCEParameters.generate()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        pending = {
            "server": config.name,
            "user": user_id,
            "mode": config.auth.mode,
            "resource": config.url,
            "scopes": scopes,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "metadata": metadata.model_dump(mode="json", exclude_none=True),
            "prm": prm.model_dump(mode="json", exclude_none=True) if prm else None,
            "verifier": encrypt_json(pkce.code_verifier, signed_in=signed_in),
            "nonce": hash_token(nonce),
            "return_to": safe_return_to(return_to),
            "whoami_url": config.auth.whoami_url,
            "grant_lifetime_days": config.auth.grant_lifetime_days,
            "signed_in": signed_in,
        }
        expires = _utc_now() + dt.timedelta(seconds=OAUTH_STATE_TTL_SECONDS)
        pending["expires_at"] = expires.isoformat()
        url = oauth_client.authorization_url(pending, state, pkce)
        await asyncio.to_thread(self.store.put, "state", hash_token(state), "", pending, expires)
        return url, nonce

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
        """Check the callback against its pending authorization, exchange *code* and store the tokens.

        Returns the new connection and where to send the browser back to.
        """
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if blocked is not None:
            raise OAuthStorageBlockedError(blocked)
        if not state or not code:
            raise OAuthError("Missing OAuth callback `state` or `code`.")
        pending = await asyncio.to_thread(self.store.take, "state", hash_token(state))
        if pending is None or (_time(pending["expires_at"]) or _utc_now()) <= _utc_now():
            raise OAuthError("Unknown, expired or already used OAuth state.")
        if not cookie_nonce or not hmac.compare_digest(hash_token(cookie_nonce), pending["nonce"]):
            raise OAuthError("OAuth callback binding cookie is missing or does not match.")
        if user_id != pending["user"]:
            raise OAuthError(
                "OAuth callback user does not match the session that started sign-in."
            )
        if pending["mode"] == "shared" and not is_admin:
            raise OAuthError("Only an administrator may connect a shared OAuth MCP server.")

        from panel_flowdash import oauth_client

        verifier = decrypt_json(pending["verifier"])
        tokens, client_info = await oauth_client.exchange_code(pending, code, verifier, iss)
        principal = display_name = None
        if pending.get("whoami_url"):
            principal, display_name = await oauth_client.whoami(
                pending["whoami_url"], tokens.access_token
            )

        server = pending["server"]
        owner = SHARED_USER_KEY if pending["mode"] == "shared" else user_id
        now = _utc_now()
        days = pending.get("grant_lifetime_days")
        record = {
            "resource": pending["resource"],
            "issuer": pending["metadata"]["issuer"],
            "scopes": (tokens.scope or "").split() or pending["scopes"],
            "principal": principal,
            "display_name": display_name,
            "authorized_at": now.isoformat(),
            "grant_expires_at": (now + dt.timedelta(days=days)).isoformat() if days else None,
            "expires_at": oauth_client.expiry(tokens),
            "status": "active",
            "signed_in": pending["signed_in"],
            "metadata": pending["metadata"],
            "prm": pending["prm"],
            "secret": encrypt_json(
                {"tokens": tokens.model_dump(mode="json"), "client_info": client_info},
                signed_in=pending["signed_in"],
            ),
        }

        def replace(old: dict[str, t.Any] | None) -> dict[str, t.Any]:
            # Strictly increasing, so a request that failed with the old token
            # can't mistake the new one for the one it sent.
            record["generation"] = (old or {}).get("generation", 0) + 1
            return record

        async with single_flight(self.store, server, owner):
            await asyncio.to_thread(self.store.update, "conn", server, owner, replace)
        info = OAuthConnectionInfo.from_record(server, owner, record)
        return info, pending["return_to"]

    async def disconnect(self, server_id: str, user_id: str) -> bool:
        """Revoke the connection's token at the server, best effort, and forget it."""
        async with single_flight(self.store, server_id, user_id):
            data = await asyncio.to_thread(self.store.take, "conn", server_id, user_id)
        if data is None:
            return False
        endpoint = (data.get("metadata") or {}).get("revocation_endpoint")
        if endpoint and data.get("secret"):
            try:
                secret = decrypt_json(data["secret"])
                from panel_flowdash import oauth_client

                await oauth_client.revoke(endpoint, secret)
            except Exception as exc:
                logger.debug("Ignoring a failed revocation for %r: %s", server_id, exc)
        return True


def oauth_manager_for(
    directory: str | Path | None, *, store: SQLOAuthStore | None = None
) -> OAuthTokenManager:
    """Return the process's manager for *store*, or for ``.flowdash/oauth.db`` in *directory*."""
    if store is None:
        if directory is None:
            raise OAuthError("OAuth needs a project directory or a database to keep tokens in.")
        try:
            from panel_flowdash import sql_store
        except ImportError as exc:
            raise OAuthError(
                "Keeping OAuth tokens needs SQLAlchemy: pip install 'panel-flowdash[sql]'."
            ) from exc
        path = Path(directory).resolve() / ".flowdash" / OAUTH_DB_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        store = sql_store.SQLOAuthStore(sql_store.database(f"sqlite:///{path}"))
    with _LOOP_LOCKS_GUARD:
        manager = getattr(store.db, "_oauth_manager", None)
        if manager is None:
            manager = store.db._oauth_manager = OAuthTokenManager(store)
        return manager


__all__ = [
    "EXPIRY_WARNING_DAYS",
    "LEASE_SECONDS",
    "OAUTH_DB_NAME",
    "OAUTH_STATE_COOKIE",
    "OAUTH_STATE_TTL_SECONDS",
    "REFRESH_SKEW_SECONDS",
    "REFRESH_TIMEOUT_SECONDS",
    "SHARED_USER_KEY",
    "OAuthConnectionInfo",
    "OAuthError",
    "OAuthReauthRequired",
    "OAuthStorageBlockedError",
    "OAuthTokenManager",
    "OAuthTransientError",
    "allowed_endpoint",
    "build_client_metadata",
    "hash_token",
    "oauth_manager_for",
    "oauth_storage_blocked",
    "oauth_user_key",
    "safe_return_to",
    "session_url_prefix",
    "single_flight",
]
