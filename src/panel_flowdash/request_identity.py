"""Verify a Panel browser login for a host's Tornado handlers."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import time
import weakref
from collections.abc import Callable, Iterable
from typing import Any

import panel as pn
from bokeh.server.contexts import BokehSessionContext
from panel.auth import AUTH_PROVIDERS, GenericLoginHandler, OAuthProvider
from tornado.httputil import HTTPServerRequest
from tornado.web import RequestHandler, decode_signed_value

from panel_flowdash._request import real_request
from panel_flowdash.auth import (
    ANONYMOUS_USER,
    AuthConfig,
    Identity,
    _decode_id_token,
    _EntraGraphAuthProvider,
    _identity_from_login,
    _raw_cookie_value,
)
from panel_flowdash.users import AccessGate, AccessSettings, UserDirectory, installed_gate

logger = logging.getLogger(__name__)


def _panel_login(request: HTTPServerRequest) -> tuple[str, dict[str, Any]] | None:
    """Verify both Panel cookies at the provider's age limit, not the document default."""
    secret = pn.config.cookie_secret
    if not secret or "is_guest" in request.cookies:
        return None

    def signed(name: str) -> bytes | None:
        value = _raw_cookie_value(request.cookies, name)
        # Panel issues v2 cookies. Tornado's legacy decoder can log a rejected value.
        return decode_signed_value(
            secret, name, value, max_age_days=pn.config.oauth_expiry, min_version=2
        )

    raw_user, token = signed("user"), signed("id_token")
    if not raw_user or not token:
        return None
    user = raw_user.decode("utf-8")
    if user.strip().lower() in ("", ANONYMOUS_USER, "guest"):
        return None
    info = _decode_id_token(token)
    now = time.time()
    if "exp" in info:
        expiry = float(info["exp"])
        if not math.isfinite(expiry) or expiry <= now:
            return None
    if "oauth_expiry" in request.cookies:
        expires = signed("oauth_expiry")
        if not expires or int(expires) <= now:
            return None
    return user, info


def _login_key(request: HTTPServerRequest) -> bytes:
    # Match the exact browser login, not just another session of the same user.
    values = [str(pn.config.oauth_provider)]
    for name in ("user", "id_token", "oauth_expiry"):
        values.append(_raw_cookie_value(request.cookies, name) or "")
    return hashlib.sha256("\0".join(values).encode()).digest()


def _matches_provider(user: str, info: dict[str, Any]) -> bool:
    # Panel signs the login and claims separately. Use the same claim its
    # OAuthLoginHandler.set_auth_cookies selected when it issued the login.
    provider = AUTH_PROVIDERS.get(pn.config.oauth_provider)
    if provider is None or provider.__module__ != "panel.auth":
        return False
    key = pn.config.oauth_jwt_user or getattr(provider, "_USER_KEY", None)
    if isinstance(key, property) and issubclass(provider, GenericLoginHandler):
        key = pn.config.oauth_extra_params.get(
            "USER_KEY", os.environ.get("PANEL_USER_KEY", "email")
        )
    return isinstance(key, str) and info.get(key) == user


class _MembershipGate(AccessGate):
    """Use project membership without the page gate's ambient admin override."""

    def __init__(self, gate: AccessGate):
        # Load the host callbacks here: their exceptions may contain credentials,
        # and AccessGate.check logs exceptions raised inside it with a traceback.
        directory = gate.directory()
        self._settings = gate.settings(directory)
        super().__init__(directory=lambda create=False: directory, provider=gate.oauth_provider())

    def settings(self, directory: UserDirectory | None = None) -> AccessSettings:
        return self._settings


class RequestIdentityResolver:
    """Resolve authenticated Panel OAuth sessions in a single project's HTTP handlers.

    Construct one per project with the gate installed by ``FlowDashApp.build_routes``.
    Call ``bind_session`` from the authenticated app factory, then ``resolve`` on
    each request. No session identifier is passed to the browser. The host owns
    route registration, origin checks, resource authorization and OAuth state.
    """

    def __init__(
        self,
        gate: AccessGate | None,
        *,
        get_auth_config: Callable[[], AuthConfig],
        trusted_proxies: Iterable[str] = (),
    ) -> None:
        self._gate = gate
        self._get_auth_config = get_auth_config
        self._trusted_proxies = tuple(trusted_proxies)
        self._sessions: dict[bytes, weakref.WeakSet[BokehSessionContext]] = {}

    def _login(self, request: HTTPServerRequest) -> tuple[str, dict[str, Any]] | None:
        gate = self._gate
        # A custom gate can impose checks in addition to membership that we
        # cannot reproduce without running the host's page authorization.
        if type(gate) is not AccessGate or gate is not installed_gate() or gate.conflict:
            return None
        if gate.url_prefix and gate.route(request.path) == request.path:
            return None
        if not pn.config.oauth_provider or pn.config.oauth_provider != gate.oauth_provider():
            return None
        login = _panel_login(request)
        if login is None or not _matches_provider(*login):
            return None
        return login

    def bind_session(self, context: BokehSessionContext, identity: Identity | None) -> bool:
        """Bind the app's signed-in principal to its actual browser cookies until teardown."""
        if not identity or not identity.oauth_user or context.destroyed:
            return False
        request = real_request(context.request)
        if request is None:
            return False
        try:
            login = self._login(request)
            if (
                login != (identity.oauth_user, identity.user_info)
                or identity.user != identity.oauth_user
            ):
                return False
            key = _login_key(request)
        except Exception:
            # An encryption backend can raise its own exception with sensitive details.
            logger.warning("Could not verify the Panel session login.")
            return False

        def unbind(session_context):
            sessions = self._sessions.get(key)
            if sessions is not None:
                sessions.discard(session_context)
                if not sessions:
                    del self._sessions[key]

        context.document.on_session_destroyed(unbind)
        self._sessions.setdefault(key, weakref.WeakSet()).add(context)
        return True

    def revoke(self, handler: RequestHandler) -> None:
        """Forget all bound tabs of this browser login before clearing cookies on logout."""
        self._sessions.pop(_login_key(handler.request), None)

    def resolve(self, handler: RequestHandler) -> Identity | None:
        """Return this request's current principal, or None to deny access (even locally)."""
        gate = self._gate
        if gate is None:
            return None
        try:
            provider = getattr(handler.application, "auth_provider", None)
            if isinstance(provider, _EntraGraphAuthProvider):
                provider = provider._inner
            if type(provider) is not OAuthProvider:
                return None
            if handler.settings.get("cookie_secret") != pn.config.cookie_secret:
                return None
            request = handler.request
            login = self._login(request)
            if login is None:
                return None
            sessions = self._sessions.get(_login_key(request), ())
            if not any(not session.destroyed for session in sessions):
                return None
            user, info = login
            membership = _MembershipGate(gate)
            decision = membership.check(info, user)
            if not decision.allowed or decision.invite is not None:
                return None
            return _identity_from_login(
                user,
                info,
                self._get_auth_config(),
                request=request,
                trusted_proxies=self._trusted_proxies,
                gate=membership,
                strict=True,
            )
        except Exception:
            # Provider and host callbacks can include credentials in exception messages.
            logger.warning("Could not verify the Panel request identity.")
            return None
