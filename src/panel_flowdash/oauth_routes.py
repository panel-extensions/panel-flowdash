"""Tornado HTTP routes for OAuth 2.1 MCP server authorization.

Registers four endpoints (under an optional ``url_prefix``):

- ``GET /oauth/client.json``: Client ID Metadata Document (CIMD) when served over HTTPS.
- ``GET /oauth/start``: starts PKCE S256 authorization for the signed-in user.
- ``GET /oauth/callback``: validates state, binding cookie, user and ``iss``, exchanges code.
- ``POST /oauth/disconnect``: revokes tokens best-effort and removes the local connection.
"""

from __future__ import annotations

import getpass
import html
import inspect
import json
import logging
import typing as t
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from tornado.web import RequestHandler

from panel_flowdash.admin.access import (
    client_address,
    is_admin as check_is_admin,
    is_loopback,
    shared_password_sign_in,
)
from panel_flowdash.auth import ANONYMOUS_USER, AuthConfig, Identity, _groups_from_claims
from panel_flowdash.mcp import (
    MCPServerConfig,
    mcp_server_authorized,
    origin_base_url,
    url_origin,
)
from panel_flowdash.oauth import (
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL_SECONDS,
    SHARED_USER_KEY,
    OAuthError,
    OAuthStorageBlockedError,
    OAuthTokenManager,
    build_client_metadata,
    oauth_storage_blocked,
    safe_return_to,
)
from panel_flowdash.value_text import error_text

logger = logging.getLogger(__name__)


@dataclass
class OAuthRouteContext:
    """Shared callbacks and settings bound into the Tornado OAuth route handlers."""

    get_manager: Callable[[], OAuthTokenManager]
    get_servers: Callable[[], Mapping[str, MCPServerConfig]]
    get_auth_config: Callable[[], AuthConfig] = AuthConfig
    get_project_admins: Callable[[], Iterable[str]] = lambda: ()
    get_public_base_url: Callable[[], str | None] = lambda: None
    trusted_proxies: tuple[str, ...] = ()
    url_prefix: str = ""
    client_name: str = "FlowDash"
    allow_http_client_metadata: bool = False
    resolve_request_user: (
        Callable[[RequestHandler], t.Awaitable[tuple[str | None, bool]]] | None
    ) = None


def _clean_prefix(prefix: str) -> str:
    stripped = (prefix or "").strip("/")
    return f"/{stripped}" if stripped else ""


def _request_origin(handler: RequestHandler, trusted_proxies: Iterable[str] = ()) -> str:
    """Return the effective ``scheme://host[:port]`` of *handler*'s incoming HTTP request."""
    req = handler.request
    proto = (req.protocol or "http").lower()
    host = req.host or "localhost"
    # Honor X-Forwarded-Proto / X-Forwarded-Host only when the TCP peer is a trusted proxy.
    from panel_flowdash.admin.access import _header, _ip, socket_peer

    peer = socket_peer(req)
    trusted = {ip for ip in (_ip(p) for p in trusted_proxies) if ip is not None}
    peer_ip = _ip(peer) if peer else None
    if peer_ip is not None and peer_ip in trusted:
        xf_proto = _header(req.headers, "X-Forwarded-Proto")
        if xf_proto:
            first_proto = xf_proto.split(",")[0].strip().lower()
            if first_proto in ("http", "https"):
                proto = first_proto
        xf_host = _header(req.headers, "X-Forwarded-Host")
        if xf_host:
            first_host = xf_host.split(",")[0].strip()
            if first_host:
                host = first_host
    return f"{proto}://{host}"


async def _panel_auth_user(handler: RequestHandler) -> str | None:
    """Read the authenticated Panel/Bokeh user from *handler*, or None if not signed in."""
    auth_provider = getattr(handler.application, "auth_provider", None)
    if auth_provider is None:
        return None
    user: t.Any = None
    get_user_async = getattr(auth_provider, "get_user_async", None)
    get_user = getattr(auth_provider, "get_user", None)
    try:
        if callable(get_user_async):
            result = get_user_async(handler)
            user = await result if inspect.isawaitable(result) else result
        elif callable(get_user):
            user = get_user(handler)
    except Exception as exc:
        logger.warning("Failed to resolve Panel auth user on OAuth route: %s", error_text(exc))
        return None
    if not isinstance(user, str) or not user.strip():
        return None
    if user in (ANONYMOUS_USER, "anonymous", "guest", "default_user"):
        return None
    return user


def _panel_user_info(handler: RequestHandler) -> dict[str, t.Any]:
    """Decode Panel's signed+encrypted ``id_token`` cookie into OIDC claims, or ``{}``."""
    try:
        import panel as pn
        from panel.auth import decode_token
        from tornado.web import decode_signed_value
    except Exception:
        return {}

    raw_cookie: bytes | None = None
    max_age = getattr(pn.config, "oauth_expiry", 1)
    try:
        if "cookie_secret" in handler.application.settings:
            raw_cookie = handler.get_secure_cookie("id_token", max_age_days=max_age)
        else:
            cookie_val = handler.get_cookie("id_token")
            secret = getattr(pn.config, "cookie_secret", None)
            if cookie_val and secret:
                raw_cookie = decode_signed_value(
                    secret, "id_token", cookie_val, max_age_days=max_age
                )
    except Exception as exc:
        logger.debug("Failed to verify Panel id_token cookie signature: %s", error_text(exc))
        return {}

    if not raw_cookie:
        return {}

    try:
        id_token = pn.state._decrypt_cookie(raw_cookie)
        if not id_token:
            return {}
        decoded = decode_token(id_token)
        return dict(decoded) if isinstance(decoded, Mapping) else {}
    except Exception as exc:
        logger.debug("Failed to decode Panel id_token cookie: %s", error_text(exc))
        return {}


async def _resolve_request_identity(
    handler: RequestHandler, ctx: OAuthRouteContext
) -> tuple[Identity | None, bool, bool, bool]:
    """Return ``(identity, signed_in, is_local, is_admin)`` for an OAuth HTTP request."""
    is_local = is_loopback(client_address(handler.request, ctx.trusted_proxies))
    oauth_user: str | None = None
    signed_in = False
    if ctx.resolve_request_user is not None:
        raw_user, raw_signed = await ctx.resolve_request_user(handler)
        if raw_user and raw_signed:
            oauth_user = raw_user
            signed_in = True
    else:
        raw_user = await _panel_auth_user(handler)
        if raw_user and not shared_password_sign_in():
            oauth_user = raw_user
            signed_in = True

    try:
        auth_cfg = ctx.get_auth_config()
    except Exception:
        auth_cfg = AuthConfig()

    if signed_in and oauth_user:
        user_info = _panel_user_info(handler)
        groups = _groups_from_claims(user_info, auth_cfg.group_claims)
        groups |= set(auth_cfg.user_groups.get(oauth_user, ()))
        identity = Identity(
            user=oauth_user,
            oauth_user=oauth_user,
            groups=frozenset(groups),
            user_info=user_info,
        )
    elif is_local:
        sys_user = getpass.getuser()
        groups = set(auth_cfg.user_groups.get(sys_user, ()))
        identity = Identity(user=sys_user, system_user=sys_user, groups=frozenset(groups))
    else:
        return None, False, False, False

    if auth_cfg.resolve_groups is not None:
        try:
            extra = auth_cfg.resolve_groups(identity)
            if extra:
                identity = Identity(
                    user=identity.user,
                    oauth_user=identity.oauth_user,
                    system_user=identity.system_user,
                    groups=identity.groups | frozenset(extra),
                    user_info=identity.user_info,
                )
        except Exception:
            logger.exception("resolve_groups failed during OAuth request")

    try:
        admins = list(ctx.get_project_admins())
    except Exception:
        admins = []
    admin_ok = (signed_in or is_local) and check_is_admin(identity, auth_cfg.admin_groups, admins)
    return identity, signed_in, is_local, admin_ok


def _render_error_page(
    handler: RequestHandler, status: int, title: str, detail: str, back_url: str
):
    handler.set_status(status)
    handler.set_header("Content-Type", "text/html; charset=utf-8")
    handler.set_header("Cache-Control", "no-store")
    safe_title = html.escape(title)
    safe_detail = html.escape(detail)
    safe_back = html.escape(safe_return_to(back_url, "/"))
    handler.finish(
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>{safe_title}</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:560px;"
        "margin:64px auto;padding:0 20px;color:#1f2937;line-height:1.5}"
        "h1{font-size:1.25rem;margin-bottom:8px}p{color:#4b5563}"
        "a{color:#0072B5;text-decoration:none;font-weight:500}</style></head>"
        f"<body><h1>{safe_title}</h1><p>{safe_detail}</p>"
        f"<p><a href='{safe_back}'>Return to FlowDash</a></p></body></html>"
    )


class _BaseOAuthHandler(RequestHandler):
    oauth_ctx: OAuthRouteContext

    def initialize(self, oauth_ctx: OAuthRouteContext) -> None:
        self.oauth_ctx = oauth_ctx

    def _effective_base_url(self) -> tuple[str, str | None]:
        req_origin = _request_origin(self, self.oauth_ctx.trusted_proxies)
        configured = self.oauth_ctx.get_public_base_url()
        public = origin_base_url(configured) if configured else None
        return req_origin, public

    def _callback_redirect_uri(self) -> str:
        req_origin, public = self._effective_base_url()
        prefix = _clean_prefix(self.oauth_ctx.url_prefix)
        base = public or req_origin
        return f"{base}{prefix}/oauth/callback"

    def _cookie_path(self) -> str:
        prefix = _clean_prefix(self.oauth_ctx.url_prefix)
        return f"{prefix}/oauth"

    def _clear_state_cookie(self) -> None:
        self.clear_cookie(OAUTH_STATE_COOKIE, path=self._cookie_path())


class OAuthClientMetadataHandler(_BaseOAuthHandler):
    """Serves the OAuth 2.1 Client ID Metadata Document (CIMD) at ``/oauth/client.json``."""

    def get(self) -> None:
        req_origin, public = self._effective_base_url()
        candidate = public or req_origin
        parsed = url_origin(candidate)
        if parsed is None or (
            parsed[0] != "https" and not self.oauth_ctx.allow_http_client_metadata
        ):
            self.set_status(404)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(
                json.dumps(
                    {
                        "error": (
                            "Client ID Metadata Document is served only over HTTPS. "
                            "Configure `auth.client_id_url` for local development or intranet setups."
                        )
                    }
                )
            )
            return
        metadata = build_client_metadata(
            candidate,
            client_name=self.oauth_ctx.client_name,
            prefix=self.oauth_ctx.url_prefix,
        )
        self.set_header("Content-Type", "application/json; charset=utf-8")
        if public:
            self.set_header("Cache-Control", "public, max-age=3600")
        else:
            self.set_header("Cache-Control", "private, no-store")
            self.set_header("Vary", "Host")
        self.finish(json.dumps(metadata, indent=2))


class OAuthStartHandler(_BaseOAuthHandler):
    """Starts an OAuth 2.1 PKCE S256 authorization flow for the current user."""

    async def get(self) -> None:
        prefix = _clean_prefix(self.oauth_ctx.url_prefix)
        default_next = f"{prefix}/admin/mcp"
        return_to = safe_return_to(
            self.get_query_argument("next", default=default_next), default_next
        )
        server_id = (self.get_query_argument("server", default="") or "").strip()
        if not server_id:
            _render_error_page(
                self, 400, "Missing MCP server", "Specify `?server=<id>` to connect.", return_to
            )
            return

        identity, signed_in, is_local, is_admin = await _resolve_request_identity(
            self, self.oauth_ctx
        )
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if identity is None or blocked is not None:
            _render_error_page(
                self,
                403,
                "OAuth connection unavailable",
                blocked or "Sign in to connect an OAuth MCP server.",
                return_to,
            )
            return

        servers = self.oauth_ctx.get_servers()
        config = servers.get(server_id)
        if config is None or not config.enabled or not config.is_oauth or config.auth is None:
            _render_error_page(
                self,
                404,
                "OAuth server not found",
                f"MCP server {server_id!r} is not enabled for OAuth.",
                return_to,
            )
            return

        if config.auth.mode == "shared":
            if not is_admin:
                _render_error_page(
                    self,
                    403,
                    "Administrator required",
                    "Only an administrator may connect a shared OAuth MCP server.",
                    return_to,
                )
                return
        elif not mcp_server_authorized(config, identity, is_admin=is_admin):
            _render_error_page(
                self,
                403,
                "Access denied",
                f"You do not have permission to connect MCP server {server_id!r}.",
                return_to,
            )
            return

        raw_extra = (self.get_query_argument("scope", default="") or "").strip()
        extra_scopes = [s for s in raw_extra.replace(",", " ").split() if s] if raw_extra else []
        req_origin, public = self._effective_base_url()
        public_for_cimd = public or (
            req_origin if (url_origin(req_origin) or ("",))[0] == "https" else None
        )

        try:
            manager = self.oauth_ctx.get_manager()
            authorize_url, cookie_nonce = await manager.start_authorization(
                config,
                user_id=identity.user,
                redirect_uri=self._callback_redirect_uri(),
                public_base_url=public_for_cimd,
                url_prefix=self.oauth_ctx.url_prefix,
                return_to=return_to,
                extra_scopes=extra_scopes,
                signed_in=signed_in,
                is_local=is_local,
            )
        except OAuthStorageBlockedError as exc:
            _render_error_page(self, 403, "OAuth storage blocked", str(exc), return_to)
            return
        except OAuthError as exc:
            _render_error_page(self, 400, "Could not start OAuth sign-in", str(exc), return_to)
            return
        except Exception as exc:
            logger.exception("Unexpected error starting OAuth flow for %r", server_id)
            _render_error_page(
                self, 502, "Could not start OAuth sign-in", error_text(exc), return_to
            )
            return

        is_https = (url_origin(public or req_origin) or ("http",))[0] == "https"
        self.set_cookie(
            OAUTH_STATE_COOKIE,
            cookie_nonce,
            httponly=True,
            samesite="Lax",
            secure=is_https,
            path=self._cookie_path(),
            max_age=int(OAUTH_STATE_TTL_SECONDS),
        )
        self.set_header("Cache-Control", "no-store")
        self.redirect(authorize_url, status=302)


class OAuthCallbackHandler(_BaseOAuthHandler):
    """Handles the OAuth 2.1 authorization callback and persists encrypted user tokens."""

    async def get(self) -> None:
        prefix = _clean_prefix(self.oauth_ctx.url_prefix)
        default_next = f"{prefix}/admin/mcp"
        cookie_nonce = self.get_cookie(OAUTH_STATE_COOKIE)
        self._clear_state_cookie()

        provider_error = (self.get_query_argument("error", default="") or "").strip()
        if provider_error:
            desc = (self.get_query_argument("error_description", default="") or "").strip()
            msg = f"{provider_error}: {desc}" if desc else provider_error
            _render_error_page(self, 400, "Authorization declined", msg, default_next)
            return

        code = (self.get_query_argument("code", default="") or "").strip()
        state = (self.get_query_argument("state", default="") or "").strip()
        iss_raw = self.get_query_argument("iss", default=None)
        iss = iss_raw.strip() if isinstance(iss_raw, str) and iss_raw.strip() else None

        identity, signed_in, is_local, is_admin = await _resolve_request_identity(
            self, self.oauth_ctx
        )
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if identity is None or blocked is not None:
            _render_error_page(
                self,
                403,
                "OAuth connection unavailable",
                blocked or "Sign in before completing OAuth authorization.",
                default_next,
            )
            return

        try:
            manager = self.oauth_ctx.get_manager()
            _info, return_to = await manager.finish_authorization(
                state=state,
                code=code,
                iss=iss,
                user_id=identity.user,
                cookie_nonce=cookie_nonce,
                signed_in=signed_in,
                is_local=is_local,
                is_admin=is_admin,
            )
        except OAuthStorageBlockedError as exc:
            _render_error_page(self, 403, "OAuth storage blocked", str(exc), default_next)
            return
        except OAuthError as exc:
            _render_error_page(self, 400, "OAuth callback rejected", str(exc), default_next)
            return
        except Exception as exc:
            logger.exception("Unexpected error completing OAuth callback")
            _render_error_page(self, 502, "OAuth callback failed", error_text(exc), default_next)
            return

        self.set_header("Cache-Control", "no-store")
        self.redirect(safe_return_to(return_to, default_next), status=302)


class OAuthDisconnectHandler(_BaseOAuthHandler):
    """Revokes and removes the current user's (or shared) OAuth connection."""

    def check_xsrf_cookie(self) -> None:
        # Enforce same-origin via Sec-Fetch-Site / Origin / Referer checks in post().
        return

    async def post(self) -> None:
        req_origin, public = self._effective_base_url()
        allowed_origins = {
            o for o in (url_origin(req_origin), url_origin(public)) if o is not None
        }
        sec_fetch_site = (self.request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            self.set_status(403)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(json.dumps({"ok": False, "error": "Cross-site disconnect refused."}))
            return

        origin_header = (self.request.headers.get("Origin") or "").strip()
        referer_header = (self.request.headers.get("Referer") or "").strip()
        if origin_header:
            request_source = url_origin(origin_header)
        elif referer_header:
            request_source = url_origin(referer_header)
        else:
            request_source = None

        if request_source is None or request_source not in allowed_origins:
            self.set_status(403)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(json.dumps({"ok": False, "error": "Cross-origin disconnect refused."}))
            return

        server_id = (self.get_body_argument("server", default="") or "").strip()
        if not server_id:
            server_id = (self.get_query_argument("server", default="") or "").strip()
        if not server_id and self.request.body:
            try:
                body = json.loads(self.request.body.decode("utf-8"))
                if isinstance(body, Mapping) and isinstance(body.get("server"), str):
                    server_id = body["server"].strip()
            except ValueError:
                pass

        if not server_id:
            self.set_status(400)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(json.dumps({"ok": False, "error": "Missing `server` parameter."}))
            return

        identity, signed_in, is_local, is_admin = await _resolve_request_identity(
            self, self.oauth_ctx
        )
        if identity is None or (not signed_in and not is_local):
            self.set_status(403)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(json.dumps({"ok": False, "error": "Sign in required."}))
            return

        servers = self.oauth_ctx.get_servers()
        config = servers.get(server_id)
        if config is None or not config.is_oauth or config.auth is None:
            self.set_status(404)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(
                json.dumps({"ok": False, "error": f"OAuth server {server_id!r} not found."})
            )
            return

        if config.auth.mode == "shared":
            if not is_admin:
                self.set_status(403)
                self.set_header("Content-Type", "application/json; charset=utf-8")
                self.finish(
                    json.dumps(
                        {"ok": False, "error": "Administrator required for shared disconnect."}
                    )
                )
                return
            user_key = SHARED_USER_KEY
        else:
            user_key = identity.user

        manager = self.oauth_ctx.get_manager()
        disconnected = await manager.disconnect(server_id, user_key)

        accept = (self.request.headers.get("Accept") or "").lower()
        next_path = self.get_body_argument("next", default=None) or self.get_query_argument(
            "next", default=None
        )
        if next_path and "application/json" not in accept:
            prefix = _clean_prefix(self.oauth_ctx.url_prefix)
            self.redirect(safe_return_to(next_path, f"{prefix}/admin/mcp"), status=302)
            return
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.finish(json.dumps({"ok": True, "disconnected": disconnected}))


def oauth_extra_patterns(
    ctx: OAuthRouteContext,
    *,
    include_prefix: bool = False,
) -> list[tuple[str, type[RequestHandler], dict[str, t.Any]]]:
    """Return Tornado ``extra_patterns`` tuples for OAuth 2.1 client metadata, start, callback, disconnect.

    By default ``include_prefix`` is False because Bokeh/Panel's ``BokehTornado``
    prepends ``server.prefix`` to every entry in ``extra_patterns`` automatically
    (while ``ctx.url_prefix`` still configures ``client_id``, ``redirect_uri``,
    the binding cookie path, and default redirect target). Pass
    ``include_prefix=True`` only when registering these routes directly on a bare
    Tornado ``Application``.
    """
    prefix = _clean_prefix(ctx.url_prefix) if include_prefix else ""
    kwargs = {"oauth_ctx": ctx}
    return [
        (rf"{prefix}/oauth/client\.json", OAuthClientMetadataHandler, kwargs),
        (rf"{prefix}/oauth/start", OAuthStartHandler, kwargs),
        (rf"{prefix}/oauth/callback", OAuthCallbackHandler, kwargs),
        (rf"{prefix}/oauth/disconnect", OAuthDisconnectHandler, kwargs),
    ]


def build_project_oauth_context(
    *,
    project_dir: Path,
    project_file: Path | None = None,
    database_url: str | None = None,
    mcp_servers: Mapping[str, t.Any] | None = None,
    get_auth_config: Callable[[], AuthConfig] = AuthConfig,
    get_project_admins: Callable[[], Iterable[str]] = lambda: (),
    trusted_proxies: Iterable[str] = (),
    url_prefix: str = "",
    client_name: str = "FlowDash",
    oauth_manager: OAuthTokenManager | None = None,
) -> OAuthRouteContext:
    """Build an :class:`OAuthRouteContext` wired to a FlowDash project directory and file."""
    from panel_flowdash.database import database_config, oauth_store
    from panel_flowdash.delivery import delivery_settings
    from panel_flowdash.mcp import MCP_SECTION, server_configs
    from panel_flowdash.oauth import oauth_manager_for
    from panel_flowdash.project import PROJECT_FILE, current_section, load_project

    resolved_dir = Path(project_dir).resolve()
    resolved_file = (
        Path(project_file).resolve() if project_file is not None else resolved_dir / PROJECT_FILE
    )

    def _load_project():
        if resolved_file.is_file():
            try:
                return load_project(resolved_file, lazy=True)
            except Exception as exc:
                logger.warning(
                    "Could not read project file %s: %s", resolved_file, error_text(exc)
                )
        return None

    def get_manager() -> OAuthTokenManager:
        if oauth_manager is not None:
            return oauth_manager
        proj = _load_project()
        db_cfg = database_config(database_url, proj)
        if db_cfg is not None:
            return oauth_manager_for(None, store=oauth_store(db_cfg))
        return oauth_manager_for(resolved_dir)

    def get_servers() -> dict[str, MCPServerConfig]:
        proj = _load_project()
        mcp_data: Mapping[str, t.Any] = {}
        if proj is not None:
            try:
                mcp_data = current_section(proj, MCP_SECTION) or {}
            except Exception as exc:
                logger.warning("Could not read mcp section: %s", error_text(exc))
        configs = server_configs(mcp_data, code_servers=mcp_servers)
        return {cfg.name: cfg for cfg in configs}

    def get_public_base_url() -> str | None:
        proj = _load_project()
        if proj is None:
            return None
        try:
            return delivery_settings(proj).base_url
        except Exception:
            return None

    return OAuthRouteContext(
        get_manager=get_manager,
        get_servers=get_servers,
        get_auth_config=get_auth_config,
        get_project_admins=get_project_admins,
        get_public_base_url=get_public_base_url,
        trusted_proxies=tuple(trusted_proxies),
        url_prefix=url_prefix,
        client_name=client_name,
    )


__all__ = [
    "OAuthCallbackHandler",
    "OAuthClientMetadataHandler",
    "OAuthDisconnectHandler",
    "OAuthRouteContext",
    "OAuthStartHandler",
    "build_project_oauth_context",
    "oauth_extra_patterns",
]
