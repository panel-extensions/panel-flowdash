"""Tornado HTTP routes for OAuth 2.1 MCP server authorization.

Registers four endpoints (under an optional ``url_prefix``):

- ``GET /oauth/client.json``: Client ID Metadata Document (CIMD) when served over HTTPS.
- ``GET /oauth/start``: starts PKCE S256 authorization for the signed-in user.
- ``GET /oauth/callback``: validates state, binding cookie, user and ``iss``, exchanges code.
- ``POST /oauth/disconnect``: forgets the user's connection.
"""

from __future__ import annotations

import json
import logging
import types
import typing as t
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from panel.io.state import set_curdoc
from tornado.httputil import HTTPServerRequest
from tornado.web import RequestHandler

from panel_flowdash._request import parse_ip, request_header, socket_peer
from panel_flowdash.admin.access import (
    client_address,
    has_sign_in,
    is_admin as check_is_admin,
    is_loopback,
)
from panel_flowdash.auth import AuthConfig, Identity, resolve_identity
from panel_flowdash.mcp import (
    MCPServerConfig,
    mcp_server_authorized,
    origin_base_url,
    url_origin,
)
from panel_flowdash.oauth import (
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL_SECONDS,
    OAuthError,
    OAuthStorageBlockedError,
    OAuthTokenManager,
    _clean_prefix,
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
    #: The sign-in gate of the app these routes belong to, if known; else
    #: every gate the request's path needs is asked.
    get_gate: Callable[[], t.Any] = lambda: None


def _request_origin(handler: RequestHandler, trusted_proxies: Iterable[str] = ()) -> str:
    """Return the effective ``scheme://host[:port]`` of *handler*'s incoming HTTP request."""
    req = handler.request
    proto = (req.protocol or "http").lower()
    host = req.host or "localhost"
    # Honor X-Forwarded-Proto / X-Forwarded-Host only when the TCP peer is a trusted proxy.
    peer = socket_peer(req)
    trusted = {ip for ip in (parse_ip(p) for p in trusted_proxies) if ip is not None}
    if peer is not None and parse_ip(peer) in trusted:
        forwarded_proto = (request_header(req.headers, "X-Forwarded-Proto") or "").split(",")[0]
        if forwarded_proto.strip().lower() in ("http", "https"):
            proto = forwarded_proto.strip().lower()
        forwarded_host = (request_header(req.headers, "X-Forwarded-Host") or "").split(",")[0]
        host = forwarded_host.strip() or host
    return f"{proto}://{host}"


class _RequestDocument:
    """Stands in for a Bokeh document, so Panel reads the signed-in user from a plain request."""

    def __init__(self, request: HTTPServerRequest):
        cookies = {name: morsel.value for name, morsel in request.cookies.items()}
        session_request = types.SimpleNamespace(cookies=cookies, headers=request.headers)
        self.session_context = types.SimpleNamespace(request=session_request)


def _resolve_request_identity(
    handler: RequestHandler, ctx: OAuthRouteContext
) -> tuple[Identity | None, bool, bool, bool]:
    """Return ``(identity, signed_in, is_local, is_admin)`` for an OAuth HTTP request.

    The identity is FlowDash's usual one (:func:`~panel_flowdash.auth.resolve_identity`),
    read from the cookies Panel's sign-in set. A request that neither signed in
    nor comes from this machine has none.
    """
    from panel_flowdash.users import ADMIN, check_request, request_gate

    is_local = is_loopback(client_address(handler.request, ctx.trusted_proxies))
    auth_config = ctx.get_auth_config()
    # The app this request belongs to decides its groups, admission and role.
    try:
        gate = request_gate(handler.request.path, ctx.get_gate())
        ambiguous = False
    except LookupError:
        gate, ambiguous = None, True
    try:
        with set_curdoc(t.cast(t.Any, _RequestDocument(handler.request))):
            identity = resolve_identity(
                auth_config,
                trusted_proxies=ctx.trusted_proxies,
                request=handler.request,
                gate=gate,
            )
            signed_in = has_sign_in(identity)
    except Exception as exc:
        # Panel raises on a sign-in cookie whose signature doesn't verify.
        logger.warning("Could not read the signed-in user of an OAuth request: %s", exc)
        return None, False, False, False
    if not signed_in and not is_local:
        return None, False, False, False
    admin = check_is_admin(identity, auth_config.admin_groups, ctx.get_project_admins())
    if signed_in and identity.oauth_user is not None:
        # The same sign-in gate as the app's pages: someone it refuses (not
        # invited, revoked) can't use these handlers, and a directory admin is one here too.
        # The host's own authorize_callback must let them in too, and a pending
        # invite is not admission yet.
        if ambiguous:
            logger.warning(
                "Refusing %s on %s: several apps are served and none owns this path",
                identity.oauth_user,
                handler.request.path,
            )
            return None, False, False, False
        with set_curdoc(t.cast(t.Any, _RequestDocument(handler.request))):
            decision = check_request(
                identity.user_info, identity.oauth_user, handler.request.path, gate=gate
            )
        if decision is not None and not decision.allowed:
            return None, False, False, False
        if decision is not None:
            admin = admin or (decision.reason in ("admin", "member") and decision.role == ADMIN)
    return identity, signed_in, is_local, admin


def _fail(handler: RequestHandler, status: int, message: str) -> None:
    # Tornado's error page shows the reason, which has to fit an HTTP status line.
    reason = " ".join(message.split()).encode("latin-1", "replace").decode("latin-1")
    handler.set_header("Cache-Control", "no-store")
    handler.send_error(status, reason=reason)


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
        if parsed is None or parsed[0] != "https":
            _fail(
                self,
                404,
                "The Client ID Metadata Document is served only over HTTPS. Configure "
                "`auth.client_id_url` for local development or intranet setups.",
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


class _Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _FlowHandler(_BaseOAuthHandler):
    """Runs ``_flow`` and answers a refusal or failure with Tornado's error page."""

    def _arg(self, name: str) -> str:
        return (self.get_query_argument(name, default="") or "").strip()

    def _identity(self, unavailable: str) -> tuple[Identity, bool, bool, bool]:
        identity, signed_in, is_local, is_admin = _resolve_request_identity(self, self.oauth_ctx)
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if identity is None or blocked is not None:
            raise _Refused(403, blocked or unavailable)
        return identity, signed_in, is_local, is_admin

    async def get(self) -> None:
        self.back = f"{_clean_prefix(self.oauth_ctx.url_prefix)}/admin/mcp"
        try:
            target = await self._flow()
        except _Refused as exc:
            _fail(self, exc.status, str(exc))
            return
        except OAuthStorageBlockedError as exc:
            _fail(self, 403, str(exc))
            return
        except OAuthError as exc:
            _fail(self, 400, str(exc))
            return
        except Exception as exc:
            logger.exception("Unexpected error in %s", type(self).__name__)
            _fail(self, 502, error_text(exc))
            return
        self.set_header("Cache-Control", "no-store")
        self.redirect(target, status=302)

    async def _flow(self) -> str:
        raise NotImplementedError


class OAuthStartHandler(_FlowHandler):
    """Starts an OAuth 2.1 PKCE S256 authorization flow for the current user."""

    async def _flow(self) -> str:
        self.back = safe_return_to(self._arg("next") or self.back, self.back)
        server_id = self._arg("server")
        if not server_id:
            raise _Refused(400, "Specify `?server=<id>` to connect.")
        identity, signed_in, is_local, is_admin = self._identity(
            "Sign in to connect an OAuth MCP server."
        )
        config = self.oauth_ctx.get_servers().get(server_id)
        if config is None or not config.enabled or config.auth is None:
            raise _Refused(404, f"MCP server {server_id!r} is not enabled for OAuth.")
        if not mcp_server_authorized(config, identity, is_admin=is_admin):
            raise _Refused(403, f"You do not have permission to connect MCP server {server_id!r}.")
        req_origin, public = self._effective_base_url()
        is_https = (url_origin(public or req_origin) or ("http",))[0] == "https"
        authorize_url, cookie_nonce = await self.oauth_ctx.get_manager().start_authorization(
            config,
            user_id=identity.user,
            redirect_uri=self._callback_redirect_uri(),
            public_base_url=public or (req_origin if is_https else None),
            url_prefix=self.oauth_ctx.url_prefix,
            return_to=self.back,
            signed_in=signed_in,
            is_local=is_local,
        )
        self.set_cookie(
            OAUTH_STATE_COOKIE,
            cookie_nonce,
            httponly=True,
            samesite="Lax",
            secure=is_https,
            path=self._cookie_path(),
            max_age=int(OAUTH_STATE_TTL_SECONDS),
        )
        return authorize_url


class OAuthCallbackHandler(_FlowHandler):
    """Handles the OAuth 2.1 authorization callback and persists encrypted user tokens."""

    async def _flow(self) -> str:
        cookie_nonce = self.get_cookie(OAUTH_STATE_COOKIE)
        self._clear_state_cookie()
        if provider_error := self._arg("error"):
            desc = self._arg("error_description")
            raise _Refused(400, f"{provider_error}: {desc}" if desc else provider_error)
        identity, signed_in, is_local, _admin = self._identity(
            "Sign in before completing OAuth authorization."
        )
        _info, return_to = await self.oauth_ctx.get_manager().finish_authorization(
            state=self._arg("state"),
            code=self._arg("code"),
            iss=self._arg("iss") or None,
            user_id=identity.user,
            cookie_nonce=cookie_nonce,
            signed_in=signed_in,
            is_local=is_local,
        )
        return safe_return_to(return_to, self.back)


class OAuthDisconnectHandler(_BaseOAuthHandler):
    """Forgets the current user's OAuth connection."""

    def check_xsrf_cookie(self) -> None:
        # post() checks Sec-Fetch-Site and the Origin or Referer itself.
        return

    def _reply(self, status: int, payload: dict[str, t.Any]) -> None:
        self.set_status(status)
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.finish(json.dumps(payload))

    def _same_origin(self) -> bool:
        req_origin, public = self._effective_base_url()
        allowed = {o for o in (url_origin(req_origin), url_origin(public)) if o is not None}
        headers = self.request.headers
        if (headers.get("Sec-Fetch-Site") or "same-origin").strip().lower() not in (
            "same-origin",
            "none",
        ):
            return False
        source = (headers.get("Origin") or "").strip() or (headers.get("Referer") or "").strip()
        return url_origin(source) in allowed

    async def post(self) -> None:
        if not self._same_origin():
            self._reply(403, {"ok": False, "error": "Cross-origin disconnect refused."})
            return
        server_id = (
            self.get_body_argument("server", default="")
            or self.get_query_argument("server", default="")
            or ""
        ).strip()
        if not server_id:
            self._reply(400, {"ok": False, "error": "Missing `server` parameter."})
            return
        identity, _signed_in, _is_local, _admin = _resolve_request_identity(self, self.oauth_ctx)
        if identity is None:
            self._reply(403, {"ok": False, "error": "Sign in required."})
            return
        config = self.oauth_ctx.get_servers().get(server_id)
        if config is None or not config.is_oauth or config.auth is None:
            self._reply(404, {"ok": False, "error": f"OAuth server {server_id!r} not found."})
            return
        disconnected = await self.oauth_ctx.get_manager().disconnect(server_id, identity.user)
        next_path = self.get_body_argument("next", default=None) or self.get_query_argument(
            "next", default=None
        )
        if next_path and "application/json" not in (self.request.headers.get("Accept") or ""):
            fallback = f"{_clean_prefix(self.oauth_ctx.url_prefix)}/admin/mcp"
            self.redirect(safe_return_to(next_path, fallback), status=302)
            return
        self._reply(200, {"ok": True, "disconnected": disconnected})


def oauth_extra_patterns(
    ctx: OAuthRouteContext,
) -> list[tuple[str, type[RequestHandler], dict[str, t.Any]]]:
    """Return Tornado ``extra_patterns`` tuples for the four OAuth routes.

    They carry no prefix: Bokeh's ``BokehTornado`` prepends ``server.prefix``
    to every extra pattern, while ``ctx.url_prefix`` still sets the client id,
    redirect URI, binding cookie path and default redirect.
    """
    kwargs = {"oauth_ctx": ctx}
    return [
        (r"/oauth/client\.json", OAuthClientMetadataHandler, kwargs),
        (r"/oauth/start", OAuthStartHandler, kwargs),
        (r"/oauth/callback", OAuthCallbackHandler, kwargs),
        (r"/oauth/disconnect", OAuthDisconnectHandler, kwargs),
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
    get_gate: Callable[[], t.Any] = lambda: None,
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
        get_gate=get_gate,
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
