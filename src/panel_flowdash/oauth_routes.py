"""Tornado HTTP routes for OAuth 2.1 MCP server authorization.

Registers four endpoints (under an optional ``url_prefix`` and the app's mount):

- ``GET /oauth/client.json``: Client ID Metadata Document (CIMD) when served over HTTPS.
- ``GET /oauth/start``: starts PKCE S256 authorization for the signed-in user, when the
  browser navigated there from FlowDash itself.
- ``GET /oauth/callback``: validates state, binding cookie, user and ``iss``, exchanges code.
- ``POST /oauth/disconnect``: forgets the user's connection.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time
import types
import typing as t
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import panel as pn
from panel.io.state import set_curdoc
from tornado.httputil import HTTPServerRequest
from tornado.web import RequestHandler

from panel_flowdash._request import parse_ip, request_header, socket_peer
from panel_flowdash.admin.access import (
    client_address,
    has_sign_in,
    is_admin as check_is_admin,
    is_loopback,
    shared_password_sign_in,
)
from panel_flowdash.auth import AuthConfig, Identity, _identity_from_login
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
from panel_flowdash.project import use_environ
from panel_flowdash.request_identity import _matches_provider, _panel_login
from panel_flowdash.users import ADMIN, _call_host, check_mount, mounted_gate
from panel_flowdash.value_text import error_text

logger = logging.getLogger(__name__)

#: How many authorizations one user can start per ``OAUTH_STATE_TTL_SECONDS``.
MAX_PENDING_PER_USER = 10

_STARTS: dict[str, deque[float]] = {}
_STARTS_LOCK = threading.Lock()


def _take_start(user: str) -> bool:
    """Count a start for *user*, or return False when they started too many lately."""
    now = time.monotonic()
    with _STARTS_LOCK:
        for key in [
            k for k, v in _STARTS.items() if not v or v[-1] <= now - OAUTH_STATE_TTL_SECONDS
        ]:
            del _STARTS[key]
        starts = _STARTS.setdefault(user, deque())
        while starts and starts[0] <= now - OAUTH_STATE_TTL_SECONDS:
            starts.popleft()
        if len(starts) >= MAX_PENDING_PER_USER:
            return False
        starts.append(now)
        return True


@dataclass
class OAuthRouteContext:
    """Shared callbacks and settings bound into the Tornado OAuth route handlers.

    *mount* is the path the app is served on below the server's prefix (see
    `~panel_flowdash.users.check_mount`) and *url_prefix* the server's prefix
    followed by it.
    """

    get_manager: Callable[[], OAuthTokenManager]
    get_servers: Callable[[], Mapping[str, MCPServerConfig]]
    get_auth_config: Callable[[], AuthConfig] = AuthConfig
    get_project_admins: Callable[[], Iterable[str]] = lambda: ()
    get_public_base_url: Callable[[], str | None] = lambda: None
    trusted_proxies: tuple[str, ...] = ()
    url_prefix: str = ""
    client_name: str = "FlowDash"
    mount: str = ""
    #: The environment the project file's ``${NAME}`` references read, None for the process's.
    get_environ: Callable[[], Mapping[str, str] | None] = lambda: None

    @contextlib.contextmanager
    def scope(self):
        """Read the project's ``${NAME}`` references from its environment inside the block."""
        environ = self.get_environ()
        if environ is None:
            yield
            return
        with use_environ(environ):
            yield


def _request_origin(handler: RequestHandler, trusted_proxies: Iterable[str] = ()) -> str:
    """Return the effective ``scheme://host[:port]`` of *handler*'s incoming HTTP request."""
    req = handler.request
    proto = (req.protocol or "http").lower()
    host = req.host or "localhost"
    # Honor X-Forwarded-Proto / X-Forwarded-Host only when the TCP peer is a trusted proxy,
    # and only the entry it appended: the ones before it came from the client.
    peer = socket_peer(req)
    trusted = {ip for ip in (parse_ip(p) for p in trusted_proxies) if ip is not None}
    if peer is not None and parse_ip(peer) in trusted:
        forwarded_proto = (request_header(req.headers, "X-Forwarded-Proto") or "").split(",")[-1]
        if forwarded_proto.strip().lower() in ("http", "https"):
            proto = forwarded_proto.strip().lower()
        forwarded_host = (request_header(req.headers, "X-Forwarded-Host") or "").split(",")[-1]
        host = forwarded_host.strip() or host
    return f"{proto}://{host}"


class _RequestDocument:
    """The MCP gate's admin callback still reads Panel's session state."""

    def __init__(self, request: HTTPServerRequest):
        cookies = {name: morsel.value for name, morsel in request.cookies.items()}
        session_request = types.SimpleNamespace(
            cookies=cookies, headers=request.headers, connection=request.connection
        )
        self.session_context = types.SimpleNamespace(request=session_request)


def _resolve_request_identity(
    handler: RequestHandler, ctx: OAuthRouteContext
) -> tuple[Identity | None, bool, bool, bool]:
    """Return ``(identity, signed_in, is_local, is_admin)`` for an OAuth HTTP request, see `_request_identity`."""
    with ctx.scope():
        return _request_identity(handler, ctx)


def _request_identity(
    handler: RequestHandler, ctx: OAuthRouteContext
) -> tuple[Identity | None, bool, bool, bool]:
    """Return ``(identity, signed_in, is_local, is_admin)`` for an OAuth HTTP request.

    The identity is FlowDash's usual one (:func:`~panel_flowdash.auth.resolve_identity`),
    read from the cookies Panel's sign-in set. A request that neither signed in
    nor comes from this machine has none. These routes are not behind Panel's
    own request handler, so they apply what it would: the provider's user claim
    has to match the signed-in user, the host's ``authorize_callback`` has to
    let them in, and only members (not someone holding an invite the app has
    not taken up yet) pass FlowDash's access gate.
    """
    is_local = is_loopback(client_address(handler.request, ctx.trusted_proxies))
    try:
        login = _panel_login(handler.request)
        if login is not None and pn.config.oauth_provider and not _matches_provider(*login):
            return None, False, False, False
        login_required = pn.config.oauth_provider or (
            pn.config.basic_auth and not shared_password_sign_in()
        )
        if login is None and (login_required or not is_local or "user" in handler.request.cookies):
            return None, False, False, False
        user, info = login or (None, {})
        auth_config = ctx.get_auth_config()
        identity = _identity_from_login(
            user, info, auth_config, trusted_proxies=ctx.trusted_proxies, request=handler.request
        )
        signed_in = has_sign_in(identity)
        if not signed_in and (login_required or not is_local):
            return None, False, False, False
        admin = check_is_admin(identity, auth_config.admin_groups, ctx.get_project_admins())
        # The gate of the app these routes are mounted with, and the host's own callback.
        gate, host = mounted_gate(ctx.mount)
        if gate is not None and pn.config.oauth_provider:
            with set_curdoc(t.cast(t.Any, _RequestDocument(handler.request))):
                decision = gate.check(identity.user_info, identity.oauth_user)
            # Only the app takes up an invitation; until then it grants nothing here.
            if not decision.allowed or decision.invite is not None:
                return None, False, False, False
            admin = admin or decision.role == ADMIN
        if host is not None:
            with set_curdoc(t.cast(t.Any, _RequestDocument(handler.request))):
                allowed = _call_host(host, info or None, handler.request.path)
            if not allowed or isinstance(allowed, str):
                return None, False, False, False
    except Exception:
        logger.warning("Could not read the signed-in user of an OAuth request.")
        return None, False, False, False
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
        with self.oauth_ctx.scope():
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
        return self.get_query_argument(name, default="").strip()

    def _identity(self, unavailable: str) -> tuple[Identity, bool, bool, bool]:
        identity, signed_in, is_local, is_admin = _resolve_request_identity(self, self.oauth_ctx)
        blocked = oauth_storage_blocked(signed_in=signed_in, is_local=is_local)
        if identity is None or blocked is not None:
            raise _Refused(403, blocked or unavailable)
        return identity, signed_in, is_local, is_admin

    async def get(self) -> None:
        self.back = f"{_clean_prefix(self.oauth_ctx.url_prefix)}/admin/mcp"
        try:
            with self.oauth_ctx.scope():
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
    """Starts an OAuth 2.1 PKCE S256 authorization flow for the current user.

    The Connect button is a link, so this is a GET; it still writes a pending
    authorization, sets the binding cookie and contacts the MCP server, so a
    request another site made the browser send is refused.
    """

    def _from_flowdash(self) -> bool:
        headers = self.request.headers
        purpose = f"{headers.get('Sec-Purpose', '')} {headers.get('Purpose', '')}".lower()
        if "prefetch" in purpose:
            return False
        # Only a top-level navigation starts a flow, not an image or frame on a FlowDash page.
        mode = (headers.get("Sec-Fetch-Mode") or "").strip().lower()
        dest = (headers.get("Sec-Fetch-Dest") or "").strip().lower()
        if (mode and mode != "navigate") or (dest and dest != "document"):
            return False
        site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site:
            return site in ("same-origin", "none")
        req_origin, public = self._effective_base_url()
        allowed = {o for o in (url_origin(req_origin), url_origin(public)) if o is not None}
        return url_origin((headers.get("Referer") or "").strip()) in allowed

    async def _flow(self) -> str:
        self.back = safe_return_to(self._arg("next") or self.back, self.back)
        if not self._from_flowdash():
            raise _Refused(403, "Start connecting from FlowDash's MCP page.")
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
        if not _take_start(identity.user):
            raise _Refused(429, "Too many connections started; try again in a few minutes.")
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
        identity, signed_in, is_local, is_admin = self._identity(
            "Sign in before completing OAuth authorization."
        )

        def authorize(server):
            config = self.oauth_ctx.get_servers().get(server)
            return bool(
                config
                and config.enabled
                and config.auth
                and mcp_server_authorized(config, identity, is_admin=is_admin)
            )

        _info, return_to = await self.oauth_ctx.get_manager().finish_authorization(
            authorize=authorize,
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
        with self.oauth_ctx.scope():
            await self._post()

    async def _post(self) -> None:
        if not self._same_origin():
            self._reply(403, {"ok": False, "error": "Cross-origin disconnect refused."})
            return
        server_id = (
            self.get_body_argument("server", default="")
            or self.get_query_argument("server", default="")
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
    """Return Tornado ``extra_patterns`` tuples for the four OAuth routes, under ``ctx.mount``.

    They carry no server prefix: Bokeh's ``BokehTornado`` prepends
    ``server.prefix`` to every extra pattern, while ``ctx.url_prefix`` still
    sets the client id, redirect URI, binding cookie path and default redirect.
    """
    mount = re.escape(check_mount(ctx.mount))
    kwargs = {"oauth_ctx": ctx}
    return [
        (rf"{mount}/oauth/client\.json", OAuthClientMetadataHandler, kwargs),
        (rf"{mount}/oauth/start", OAuthStartHandler, kwargs),
        (rf"{mount}/oauth/callback", OAuthCallbackHandler, kwargs),
        (rf"{mount}/oauth/disconnect", OAuthDisconnectHandler, kwargs),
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
    mount: str = "",
) -> OAuthRouteContext:
    """Build an :class:`OAuthRouteContext` wired to a FlowDash project directory and file.

    *url_prefix* is the server's prefix and *mount* the path the app is
    served on below it.
    """
    from panel_flowdash.database import database_config, oauth_store
    from panel_flowdash.delivery import delivery_settings
    from panel_flowdash.mcp import MCP_SECTION, server_configs
    from panel_flowdash.oauth import oauth_manager_for
    from panel_flowdash.project import (
        PROJECT_FILE,
        ProjectEnviron,
        current_section,
        environ_for,
        load_project,
    )

    resolved_dir = Path(project_dir).resolve()
    resolved_file = (
        (resolved_dir / project_file).resolve()
        if project_file is not None
        else resolved_dir / PROJECT_FILE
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
        db_cfg = database_config(database_url, proj, project_dir=resolved_dir)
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
        return delivery_settings(proj).base_url

    def get_environ() -> Mapping[str, str] | None:
        # Restricted in workspace mode (`FlowDashApp.build_routes`' env_allowlist).
        environ = environ_for(resolved_dir)
        return environ if isinstance(environ, ProjectEnviron) else None

    return OAuthRouteContext(
        get_manager=get_manager,
        get_servers=get_servers,
        get_auth_config=get_auth_config,
        get_project_admins=get_project_admins,
        get_public_base_url=get_public_base_url,
        trusted_proxies=tuple(trusted_proxies),
        url_prefix=url_prefix.rstrip("/") + check_mount(mount),
        client_name=client_name,
        mount=mount,
        get_environ=get_environ,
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
