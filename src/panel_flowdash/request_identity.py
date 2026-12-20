"""Verify a Panel browser login for a host's Tornado handlers."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
import weakref
from collections.abc import Callable, Iterable
from typing import Any

import panel as pn
from bokeh.server.contexts import BokehSessionContext
from panel.auth import AUTH_PROVIDERS, GenericLoginHandler, OAuthLoginHandler, OAuthProvider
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
from panel_flowdash.users import (
    EMAIL_REQUIRED_PROVIDERS,
    SIGNED_IN,
    AccessGate,
    _subject,
    decide,
    email_unverified,
    installed_gate,
    signed_in_email,
)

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
    # An OAuth login ends when its token does: either the token or Panel's signed
    # oauth_expiry cookie has to say when, since a client can drop the cookie but
    # not forge it. A basic-auth login has no token; the cookies' age bounds it.
    expiries = []
    try:
        if "exp" in info:
            expiries.append(float(info["exp"]))
        if "oauth_expiry" in request.cookies or ("exp" not in info and pn.config.oauth_provider):
            expires = signed("oauth_expiry")
            if not expires:
                return None
            expiries.append(float(expires))
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(e) and e > now for e in expiries):
        return None
    return user, info


def _login_key(request: HTTPServerRequest) -> bytes:
    # Panel rotates oauth_expiry on token refresh without changing the login.
    values = [
        str(pn.config.oauth_provider),
        _raw_cookie_value(request.cookies, "user") or "",
        _raw_cookie_value(request.cookies, "id_token") or "",
    ]
    return hashlib.sha256("\0".join(values).encode()).digest()


def _matches_provider(user: str, info: dict[str, Any]) -> bool:
    # Panel signs the login and claims separately. Use the same claim its
    # OAuthLoginHandler.set_auth_cookies selected when it issued the login.
    provider = AUTH_PROVIDERS.get(pn.config.oauth_provider)
    if (
        provider is None
        or provider.__module__ != "panel.auth"
        or not issubclass(provider, OAuthLoginHandler)
    ):
        return False
    key = pn.config.oauth_jwt_user or getattr(provider, "_USER_KEY", None)
    if isinstance(key, property) and issubclass(provider, GenericLoginHandler):
        key = pn.config.oauth_extra_params.get(
            "USER_KEY", os.environ.get("PANEL_USER_KEY", "email")
        )
    return isinstance(key, str) and info.get(key) == user


def _membership_groups(gate: AccessGate, user: str, info: dict[str, Any]) -> frozenset[str] | None:
    """Return current directory groups or None to refuse the request."""
    # AccessGate.check uses the page's ambient admin status and logs query
    # exceptions verbatim. Keep lookup errors inside resolve's redacted boundary.
    provider = str(gate.oauth_provider()).strip().lower()
    email = signed_in_email(info, user, provider)
    if email_unverified(info) or (not email and provider in EMAIL_REQUIRED_PROVIDERS):
        return None
    directory = gate.directory()
    settings = gate.settings(directory)
    if directory is None and settings.mode != SIGNED_IN:
        directory = gate.directory(create=True)
        if directory is None:
            return None

    person = directory.person(email) if directory is not None and email else None
    if directory is not None and (person is None or not person.active):
        # Only the app can consume an invitation and establish membership.
        if email and directory.invite_for(email) is not None:
            return None
        if directory.account_refused(provider, _subject(info), user):
            return None
    if not decide(email, settings, person=person, user=user).allowed:
        return None
    return frozenset(person.groups) if person is not None and person.active else frozenset()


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
        self._lock = threading.Lock()

    def _login(self, request: HTTPServerRequest) -> tuple[str, dict[str, Any]] | None:
        gate = self._gate
        # Custom gates and host callbacks can impose extra page-only checks.
        if type(gate) is not AccessGate or gate is not installed_gate() or gate.conflict:
            return None
        if getattr(pn.config.authorize_callback, "_flowdash_inner", None) is not None:
            return None
        if gate.url_prefix and gate.route(request.path) == request.path:
            return None
        if not pn.config.oauth_provider or pn.config.oauth_provider != gate.oauth_provider():
            return None
        login = _panel_login(request)
        if login is None or not _matches_provider(*login):
            return None
        return login

    def bind_session(self, context: BokehSessionContext | None, identity: Identity | None) -> bool:
        """Bind the app's signed-in principal to its actual browser cookies until teardown."""
        if context is None or context.destroyed or not identity or not identity.oauth_user:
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
            with self._lock:
                sessions = self._sessions.get(key)
                if sessions is not None:
                    sessions.discard(session_context)
                    if not sessions:
                        del self._sessions[key]

        with self._lock:
            context.document.on_session_destroyed(unbind)
            self._sessions.setdefault(key, weakref.WeakSet()).add(context)
        return True

    def revoke(self, handler: RequestHandler) -> None:
        """Forget all bound tabs of this browser login before clearing cookies on logout."""
        key = _login_key(handler.request)
        with self._lock:
            self._sessions.pop(key, None)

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
            if getattr(handler.application, "prefix", "").rstrip("/") != gate.url_prefix:
                return None
            if handler.settings.get("cookie_secret") != pn.config.cookie_secret:
                return None
            request = handler.request
            login = self._login(request)
            if login is None:
                return None
            key = _login_key(request)
            with self._lock:
                sessions = tuple(self._sessions.get(key, ()))
                if not sessions:
                    self._sessions.pop(key, None)
                    return None
            if all(session.destroyed for session in sessions):
                return None
            user, info = login
            groups = _membership_groups(gate, user, info)
            if groups is None:
                return None
            return _identity_from_login(
                user,
                info,
                self._get_auth_config(),
                request=request,
                trusted_proxies=self._trusted_proxies,
                directory_groups=groups,
                strict=True,
            )
        except Exception:
            # Provider and host callbacks can include credentials in exception messages.
            logger.warning("Could not verify the Panel request identity.")
            return None
