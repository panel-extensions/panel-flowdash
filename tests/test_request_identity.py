"""Host handlers get a fresh principal only for a bound Panel browser login."""

from __future__ import annotations

import json
import logging
import time
import weakref

import panel as pn
import pytest
from bokeh.document import Document
from bokeh.server.tornado import BokehTornado
from panel.auth import OAuthProvider
from panel.io.server import RequestProxy
from panel.io.state import set_curdoc
from panel.util import base64url_encode
from tornado.httputil import HTTPHeaders, HTTPServerRequest, RequestStartLine
from tornado.testing import AsyncHTTPTestCase
from tornado.web import RequestHandler, create_signed_value

from panel_flowdash import AuthConfig, Identity, RequestIdentityResolver, resolve_identity
from panel_flowdash.users import AccessGate, install_gate, open_directory

SECRET = "test-project-cookie-secret"
PREFIX = "/team"


def _log_request(handler):
    logging.getLogger("host").info(
        "%s %s %d", handler.request.method, handler.request.path, handler.get_status()
    )


class _Session:
    def __init__(self, cookie):
        self.request = HTTPServerRequest(
            start_line=RequestStartLine("GET", "/team/", "HTTP/1.0"),
            headers=HTTPHeaders({"Cookie": cookie}),
        )
        self.document = Document()
        self.destroyed = False

    def close(self):
        self.destroyed = True
        for callback in self.document.session_destroyed_callbacks:
            callback(self)


class _HostHandler(RequestHandler):
    def initialize(self, resolver):
        self.resolver = resolver

    def get(self):
        identity = self.resolver.resolve(self)
        if identity is None:
            self.set_status(403)
        else:
            self.set_header("X-Principal", identity.user)
            self.set_header("X-Groups", ",".join(sorted(identity.groups)))
            if self.request.path.endswith("/logout"):
                self.resolver.revoke(self)
        self.finish()

    head = get


def _login(user="alice", *, age=0, secret=SECRET, expires=None, **claims):
    info = {"login": user, "email": f"{user}@example.org", "email_verified": True, **claims}
    token = base64url_encode(json.dumps(info))
    if pn.state.encryption is not None:
        token = pn.state.encryption.encrypt(token.encode())
    values = {"user": user, "id_token": token}
    if expires is not None:
        values["oauth_expiry"] = str(expires)
    issued = time.time() - age
    jar = []
    for name, value in values.items():
        signed = create_signed_value(secret, name, value, clock=lambda: issued)
        jar.append(f"{name}={signed.decode()}")
    return "; ".join(jar), Identity(user=user, oauth_user=user, user_info=info)


class TestRequestIdentity(AsyncHTTPTestCase):
    def get_app(self):
        self.patch = pytest.MonkeyPatch()
        self.addCleanup(self.patch.undo)
        self.patch.setenv("PANEL_COOKIE_SECRET", SECRET)
        self.patch.setenv("PANEL_OAUTH_EXPIRY", "1")
        self.patch.setattr(pn.config, "oauth_provider", "github")
        self.patch.setattr(pn.config, "authorize_callback", None)
        self.patch.setattr(pn.state, "encryption", None)
        self.patch.setattr(pn.state, "_on_session_created_internal", [])
        self.patch.setattr(pn.state, "_on_session_destroyed", [])
        self.directory = None
        self.gate = AccessGate(
            directory=lambda create=False: self.directory,
            is_admin=lambda: True,
            url_prefix=PREFIX,
            key="team",
        )
        install_gate(self.gate)
        self.auth = AuthConfig(group_header="X-Groups")
        self.resolver = RequestIdentityResolver(self.gate, get_auth_config=lambda: self.auth)
        self.cookie, self.identity = _login(groups=["staff"])
        self.session = _Session(self.cookie)
        assert self.resolver.bind_session(self.session, self.identity)
        return BokehTornado(
            {},
            prefix=PREFIX,
            cookie_secret=SECRET,
            auth_provider=OAuthProvider(),
            extra_patterns=[
                (r"/(?:file|callback|logout)", _HostHandler, {"resolver": self.resolver})
            ],
            log_function=_log_request,
        )

    def test_document_and_http_handler_resolve_the_same_login(self):
        cookie, _ = _login("bob", groups=["sales"])
        context = _Session(cookie)
        context.request = RequestProxy(context.request)
        context.document._session_context = weakref.ref(context)
        with set_curdoc(context.document):
            identity = resolve_identity(self.auth)
            assert self.resolver.bind_session(context, identity)
        result = self.fetch("/team/file", headers={"Cookie": cookie})
        assert result.headers["X-Principal"] == identity.user == "bob"
        assert result.headers["X-Groups"] == "sales"

    def test_prefixed_get_head_range_and_callback(self):
        headers = {"Cookie": self.cookie, "X-Groups": "admin", "X-Forwarded-User": "bob"}
        for path, method, extra in [
            ("file", "GET", {}),
            ("file", "HEAD", {}),
            ("file", "GET", {"Range": "bytes=1-3"}),
            ("callback?code=private-code&state=state", "GET", {}),
        ]:
            response = self.fetch(f"/team/{path}", method=method, headers=headers | extra)
            assert response.code == 200
            assert response.headers["X-Principal"] == "alice"
            assert response.headers["X-Groups"] == "staff"

    def test_loopback_and_request_fields_cannot_replace_the_login(self):
        response = self.fetch(
            "/team/file?user=alice&token=token&bokeh-session-id=session",
            headers={"X-User": "alice", "X-Forwarded-For": "127.0.0.1"},
        )
        assert response.code == 403
        for cookie in [
            "user=alice",
            "user=guest",
            self.cookie.split(";")[0],
            self.cookie + "; is_guest=1",
        ]:
            assert self.fetch("/team/file", headers={"Cookie": cookie}).code == 403

    def test_switched_login_and_mismatched_cookies(self):
        for user in ["alice", "bob"]:
            cookie, identity = _login(user, sub="different-login")
            assert self.fetch("/team/callback", headers={"Cookie": cookie}).code == 403
            assert not self.resolver.bind_session(_Session(cookie), self.identity)
        session = _Session(cookie)
        assert self.resolver.bind_session(session, identity)
        response = self.fetch("/team/file", headers={"Cookie": cookie})
        assert response.headers["X-Principal"] == "bob"
        mixed = self.cookie.split(";")[0] + ";" + cookie.split(";")[1]
        wrong = Identity(user="alice", oauth_user="alice", user_info=identity.user_info)
        assert not self.resolver.bind_session(_Session(mixed), wrong)
        assert self.fetch("/team/file", headers={"Cookie": mixed}).code == 403

    def test_missing_unsupported_or_replaced_provider(self):
        headers = {"Cookie": self.cookie}
        self.patch.setattr(pn.config, "oauth_provider", None)
        assert self.fetch("/team/file", headers=headers).code == 403
        self.patch.setattr(pn.config, "oauth_provider", "google")
        assert self.fetch("/team/file", headers=headers).code == 403
        self.patch.setattr(pn.config, "oauth_provider", "github")
        self._app.auth_provider = object()
        assert self.fetch("/team/file", headers=headers).code == 403

    def test_expired_or_foreign_credentials(self):
        for options in [
            {"age": 2 * 86400},
            {"secret": "another-project"},
            {"expires": 1},
            {"exp": 1},
            {"exp": "NaN"},
        ]:
            cookie, identity = _login(**options)
            assert not self.resolver.bind_session(_Session(cookie), identity)
            assert self.fetch("/team/file", headers={"Cookie": cookie}).code == 403
        self.patch.setenv("PANEL_OAUTH_EXPIRY", "0")
        assert self.fetch("/team/file", headers={"Cookie": self.cookie}).code == 403

    def test_logout_and_last_session_end(self):
        headers = {"Cookie": self.cookie}
        other = _Session(self.cookie)
        assert self.resolver.bind_session(other, self.identity)
        self.session.close()
        assert self.fetch("/team/file", headers=headers).code == 200
        other.close()
        assert self.fetch("/team/file", headers=headers).code == 403
        session = _Session(self.cookie)
        assert self.resolver.bind_session(session, self.identity)
        assert self.fetch("/team/logout", headers=headers).code == 200
        assert self.fetch("/team/file").code == 403
        assert self.fetch("/team/file", headers=headers).code == 403

    def test_project_and_prefix_are_pinned(self):
        headers = {"Cookie": self.cookie}
        session = _Session(self.cookie)
        session.request.path = "/team-two/"
        assert not self.resolver.bind_session(session, self.identity)
        self.patch.setattr(pn.config, "authorize_callback", None)
        assert self.fetch("/team/file", headers=headers).code == 403
        install_gate(AccessGate(directory=lambda create=False: None, key="another"))
        assert self.fetch("/team/file", headers=headers).code == 403

    def test_live_groups_and_revocation_override_ambient_admin(self):
        headers = {"Cookie": self.cookie, "Range": "bytes=0-4"}
        self.directory = open_directory("sqlite:///:memory:")
        self.addCleanup(self.directory.db.dispose)
        self.directory.add_member("alice@example.org", groups=["finance"])
        response = self.fetch("/team/file", headers=headers)
        assert response.headers["X-Groups"] == "finance,staff"
        self.auth = AuthConfig(user_groups={"alice": ["sales"]})
        self.directory.set_groups("alice@example.org", [])
        response = self.fetch("/team/file", headers=headers)
        assert response.headers["X-Groups"] == "sales,staff"
        self.directory.revoke("alice@example.org")
        assert self.fetch("/team/file", headers=headers).code == 403
        assert self.fetch("/team/callback", headers=headers).code == 403

    def test_directory_errors_deny_without_logging_callback_details(self):
        def unavailable(create=False):
            raise RuntimeError("private-directory-dsn")

        self.directory = None
        self.patch.setattr(self.gate, "directory", unavailable)
        with self.assertLogs(level="WARNING") as logs:
            response = self.fetch("/team/file", headers={"Cookie": self.cookie})
        assert response.code == 403
        assert "private-directory-dsn" not in str(logs.output)

    def test_encrypted_panel_claims(self):
        fernet = pytest.importorskip("cryptography.fernet").Fernet
        self.patch.setattr(pn.state, "encryption", fernet(fernet.generate_key()))
        cookie, identity = _login("bob")
        session = _Session(cookie)
        assert self.resolver.bind_session(session, identity)
        response = self.fetch("/team/file", headers={"Cookie": cookie})
        assert response.headers["X-Principal"] == "bob"

    def test_verification_failure_has_no_credentials_in_logs_or_response(self):
        def groups(identity):
            raise ValueError(f"private-code {self.cookie}")

        self.auth = AuthConfig(resolve_groups=groups)
        with self.assertLogs(level="INFO") as logs:
            result = self.fetch(
                "/team/callback?code=private-code", headers={"Cookie": self.cookie}
            )
            self.fetch("/team/file", headers={"Cookie": "user=private-code; id_token=invalid"})
        assert result.code == 403
        output = result.body.decode() + str(logs.output)
        assert "GET /team/callback 403" in output
        assert "private-code" not in output
        assert self.cookie not in output
        assert SECRET not in output
