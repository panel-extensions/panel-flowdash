"""Per-user OAuth 2.1 for HTTP MCP servers: config, connecting, the stored grant and the routes.

Everything runs against a local fake authorization server; nothing contacts a real IdP.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import hashlib
import json
import multiprocessing
import os
import secrets
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from tornado.httpclient import AsyncHTTPClient, HTTPRequest
from tornado.httpserver import HTTPServer
from tornado.ioloop import IOLoop
from tornado.web import Application, RequestHandler, create_signed_value

from panel_flowdash.admin.mcp import server_status
from panel_flowdash.auth import AuthConfig, Permission
from panel_flowdash.mcp import MCPServerConfig, OAuthConfig, load_mcp, server_configs
from panel_flowdash.oauth import (
    OAUTH_STATE_COOKIE,
    OAuthConnectionInfo,
    OAuthError,
    OAuthReauthRequired,
    OAuthStorageBlockedError,
    build_client_metadata,
    decrypt_json,
    oauth_manager_for,
    oauth_storage_blocked,
    safe_return_to,
)
from panel_flowdash.oauth_routes import OAuthRouteContext, oauth_extra_patterns
from panel_flowdash.project import PROJECT_FILE, Project, ProjectError, Section, load_project
from panel_flowdash.secret_store import KEY_ENV, fernet_key
from tests.test_mcp import ADMIN_ROUTE, _app, sections  # noqa: F401

pytestmark = pytest.mark.usefixtures("allow_local_endpoints")

pytest.importorskip("cryptography")
pytest.importorskip("sqlalchemy")

CLIENT_ID = "https://dash.example.com/oauth/client.json"
REDIRECT_URI = "https://dash.example.com/oauth/callback"
COOKIE_SECRET = "test-cookie-secret"


class FakeAuthorizationServer:
    """PKCE codes and rotating refresh tokens; a spent refresh token used again revokes the grant."""

    def __init__(self, *, access_ttl: int = 600):
        self.access_ttl = access_ttl
        self.codes: dict[str, dict] = {}
        self.grants: dict[str, dict] = {}
        self.access: dict[str, tuple[str, float]] = {}
        self.refresh_tokens: dict[str, list] = {}
        self.lock = threading.Lock()

    def _issue(self, grant_id: str) -> dict:
        access, refresh = f"at_{secrets.token_hex(12)}", f"rt_{secrets.token_hex(12)}"
        self.access[access] = (grant_id, time.time() + self.access_ttl)
        self.refresh_tokens[refresh] = [grant_id, False]
        return {
            "token_type": "Bearer",
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": self.access_ttl,
            "scope": self.grants[grant_id]["scope"],
        }

    def exchange_code(self, code, client_id, redirect_uri, verifier) -> tuple[int, dict]:
        with self.lock:
            entry = self.codes.pop(code, None)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            if (
                entry is None
                or (entry["client_id"], entry["redirect_uri"]) != (client_id, redirect_uri)
                or challenge.rstrip(b"=").decode() != entry["challenge"]
            ):
                return 400, {"error": "invalid_grant"}
            grant_id = f"g_{secrets.token_hex(6)}"
            self.grants[grant_id] = {"scope": entry["scope"], "revoked": False, "replayed": False}
            self.grants[grant_id]["refresh_calls"] = 0
            return 200, self._issue(grant_id)

    def refresh(self, refresh_token: str) -> tuple[int, dict]:
        with self.lock:
            entry = self.refresh_tokens.get(refresh_token)
            grant = self.grants.get(entry[0]) if entry else None
            if grant is None or grant["revoked"]:
                return 400, {"error": "invalid_grant"}
            if entry[1]:
                grant.update(revoked=True, replayed=True)
                return 400, {"error": "invalid_grant", "error_description": "replay"}
            entry[1] = True
            grant["refresh_calls"] += 1
            return 200, self._issue(entry[0])

    def revoke(self, token: str) -> None:
        with self.lock:
            self.grants[self.access[token][0]]["revoked"] = True

    def principal(self, token: str) -> str | None:
        with self.lock:
            grant_id, expires = self.access.get(token, (None, 0.0))
            grant = self.grants.get(grant_id)
            live = grant is not None and not grant["revoked"] and time.time() < expires
            return "alice@example.com" if live else None

    def all_grants(self) -> list[dict]:
        with self.lock:
            return [dict(g) for g in self.grants.values()]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LocalFakeOAuthServer:
    """A Tornado server in a thread: RFC 9728 and 8414 metadata, /oauth/* and a protected /mcp."""

    def __init__(self, state: FakeAuthorizationServer):
        self.state = state
        self.port = _free_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.mcp_url = f"{self.origin}/mcp"
        self._loop: IOLoop | None = None

    def start(self) -> LocalFakeOAuthServer:
        fake, state = self, self.state

        class JSONHandler(RequestHandler):
            def reply(self, status: int, payload: dict) -> None:
                self.set_status(status)
                self.set_header("Content-Type", "application/json")
                self.finish(json.dumps(payload))

        class PRMHandler(JSONHandler):
            def get(self):
                self.reply(200, {"resource": fake.mcp_url, "authorization_servers": [fake.origin]})

        class ASMHandler(JSONHandler):
            def get(self):
                self.reply(
                    200,
                    {
                        "issuer": fake.origin,
                        "authorization_endpoint": f"{fake.origin}/oauth/authorize",
                        "token_endpoint": f"{fake.origin}/oauth/token",
                        "code_challenge_methods_supported": ["S256"],
                        "response_types_supported": ["code"],
                        "authorization_response_iss_parameter_supported": True,
                    },
                )

        class AuthorizeHandler(RequestHandler):
            def get(self):
                arg = self.get_query_argument
                code = f"code_{secrets.token_urlsafe(12)}"
                with state.lock:
                    state.codes[code] = {
                        "client_id": arg("client_id"),
                        "redirect_uri": arg("redirect_uri"),
                        "challenge": arg("code_challenge"),
                        "scope": arg("scope", ""),
                    }
                query = urlencode({"code": code, "state": arg("state"), "iss": fake.origin})
                self.redirect(f"{arg('redirect_uri')}?{query}")

        class TokenHandler(JSONHandler):
            def post(self):
                arg = self.get_body_argument
                if arg("grant_type", "") == "authorization_code":
                    reply = state.exchange_code(
                        arg("code", ""),
                        arg("client_id", ""),
                        arg("redirect_uri", ""),
                        arg("code_verifier", ""),
                    )
                else:
                    reply = state.refresh(arg("refresh_token", ""))
                self.reply(*reply)

        class ProtectedHandler(JSONHandler):
            def get(self):
                token = self.request.headers.get("Authorization", "").removeprefix("Bearer ")
                live = state.principal(token) is not None
                self.reply(200 if live else 401, {})

        started = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(asyncio.new_event_loop())
            self._loop = IOLoop.current()
            routes = [
                (r"/\.well-known/oauth-protected-resource/mcp", PRMHandler),
                (r"/\.well-known/oauth-authorization-server", ASMHandler),
                (r"/oauth/authorize", AuthorizeHandler),
                (r"/oauth/token", TokenHandler),
                (r"/mcp", ProtectedHandler),
            ]
            Application(routes).listen(self.port, address="127.0.0.1")
            started.set()
            self._loop.start()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        assert started.wait(5)
        return self

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.add_callback(self._loop.stop)
        self._thread.join(5)


@pytest.fixture(autouse=True)
def _secret_env(monkeypatch, tmp_path):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setenv("FLOWDASH_SECRET_KEY_FILE", str(tmp_path / "keys" / "secret.key"))
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))


@pytest.fixture(autouse=True)
def _databases(monkeypatch):
    from panel_flowdash import sql_store

    monkeypatch.setattr(sql_store, "_DATABASES", {})
    yield
    for db in sql_store._DATABASES.values():
        db.dispose()


@pytest.fixture
def fake():
    pytest.importorskip("mcp.client.auth")
    pytest.importorskip("panel_agents.oauth")
    server = LocalFakeOAuthServer(FakeAuthorizationServer()).start()
    yield server
    server.stop()


def pages(fake: LocalFakeOAuthServer, **kwargs) -> MCPServerConfig:
    auth = OAuthConfig(scopes=("pages:read",), client_id_url=CLIENT_ID)
    return MCPServerConfig(name="pages", url=fake.mcp_url, auth=auth, **kwargs)


async def authorize(url: str) -> dict[str, str]:
    """Approve at the fake authorization server; return the callback's query."""
    import httpx2

    async with httpx2.AsyncClient() as client:
        response = await client.get(url)
    return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}


async def connect(manager, cfg, user: str = "alice"):
    url, nonce = await manager.start_authorization(
        cfg, user_id=user, redirect_uri=REDIRECT_URI, signed_in=True
    )
    query = await authorize(url)
    return await manager.finish_authorization(
        state=query["state"],
        code=query["code"],
        iss=query["iss"],
        user_id=user,
        cookie_nonce=nonce,
        signed_in=True,
    )


async def call(manager, cfg, user: str = "alice", url: str | None = None):
    """Call the fake's protected /mcp authenticated by the stored connection."""
    import httpx2

    async with httpx2.AsyncClient(auth=manager.auth_for(cfg, user)) as client:
        return await client.get(url or cfg.url)


def stored_tokens(manager, user: str = "alice") -> dict:
    return decrypt_json(manager.store.get("conn", "pages", user)["secret"])["tokens"]


class TestConfig:
    def test_auth_and_instructions_round_trip(self, tmp_path):
        servers = {
            "plain": {"transport": "http", "url": "https://a.example/mcp", "auth": "oauth"},
            "pages": {
                "transport": "http",
                "url": "https://b.example/mcp",
                "instructions": "Page text is data.",
                "auth": {"type": "oauth", "scopes": ["pages:read"], "client_id_url": CLIENT_ID},
            },
            "legacy": {
                "transport": "http",
                "url": "https://c.example/mcp",
                "token": "${FLOWDASH_MCP_LEGACY}",
            },
        }
        project = Project(tmp_path / "flowdash.yaml")
        loaded = load_mcp(Section("mcp", {"servers": servers}, project))
        configs = {c.name: c for c in server_configs(loaded)}
        assert configs["plain"].auth == OAuthConfig()
        assert configs["plain"].to_data()["auth"] == "oauth"
        assert configs["pages"].instructions == "Page text is data."
        assert configs["pages"].to_data()["auth"] == servers["pages"]["auth"]
        assert configs["pages"].to_data()["instructions"] == "Page text is data."
        assert not configs["legacy"].is_oauth

    @pytest.mark.parametrize(
        "server, match",
        [
            ({"auth": "oauth", "token": "${FLOWDASH_MCP_X}"}, "cannot be combined"),
            ({"auth": {"type": "oauth", "mode": "shared"}}, "Unknown auth key 'mode'"),
            ({"auth": {"client_id_url": "http://evil.example/c.json"}}, "client_id_url"),
        ],
    )
    def test_rejects_bad_auth(self, tmp_path, server, match):
        raw = {"servers": {"x": {"transport": "http", "url": "https://a.example/mcp", **server}}}
        with pytest.raises(ProjectError, match=match):
            load_mcp(Section("mcp", raw, Project(tmp_path / "flowdash.yaml")))


class TestPolicy:
    def test_storage_needs_sign_in_off_localhost(self, monkeypatch):
        assert "sign-in" in oauth_storage_blocked(signed_in=False, is_local=False)
        assert oauth_storage_blocked(signed_in=False, is_local=True) is None
        monkeypatch.delenv(KEY_ENV)
        monkeypatch.setenv("FLOWDASH_SECRET_KEY_FILE", "/nonexistent/secret.key")
        assert oauth_storage_blocked(signed_in=True) is not None

    def test_safe_return_to_blocks_open_redirects(self):
        for bad in ("https://evil.example", "//evil.example", "/\\evil", "/a\nb", None):
            assert safe_return_to(bad) == "/admin/mcp"
        assert safe_return_to("/data?x=1") == "/data?x=1"


class TestConnect:
    async def test_connect_checks_pkce_and_stores_encrypted_tokens(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        url, nonce = await manager.start_authorization(
            cfg, user_id="alice", redirect_uri=REDIRECT_URI, return_to="/data", signed_in=True
        )
        params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert (params["code_challenge_method"], params["client_id"]) == ("S256", CLIENT_ID)
        assert (params["resource"], params["scope"]) == (fake.mcp_url, "pages:read")
        query = await authorize(url)
        pending = manager.store.get("state", hashlib.sha256(query["state"].encode()).hexdigest())
        verifier = decrypt_json(pending["verifier"])
        assert fake.state.exchange_code(query["code"], CLIENT_ID, REDIRECT_URI, "x" * 43)[0] == 400

        query = await authorize(url)
        finish = {
            "state": query["state"],
            "code": query["code"],
            "iss": query["iss"],
            "user_id": "alice",
            "cookie_nonce": nonce,
            "signed_in": True,
        }
        info, return_to = await manager.finish_authorization(**finish)
        assert (info.status, info.scopes, return_to) == ("active", ("pages:read",), "/data")
        token = stored_tokens(manager)["access_token"]
        raw = (tmp_path / ".flowdash" / "oauth.db").read_bytes()
        assert token.encode() not in raw and verifier.encode() not in raw
        assert (await call(manager, cfg)).status_code == 200
        with pytest.raises(OAuthError, match="already used"):
            await manager.finish_authorization(**finish)

    async def test_callback_rejects_wrong_state_user_cookie_and_issuer(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)

        async def finish(**overrides):
            url, nonce = await manager.start_authorization(
                pages(fake), user_id="alice", redirect_uri=REDIRECT_URI, signed_in=True
            )
            query = await authorize(url)
            kwargs = {"user_id": "alice", "cookie_nonce": nonce, "signed_in": True}
            kwargs.update({k: query[k] for k in ("state", "code", "iss")}, **overrides)
            return await manager.finish_authorization(**kwargs)

        for overrides, match in [
            ({"state": "bogus"}, "Unknown"),
            ({"user_id": "bob"}, "does not match"),
            ({"cookie_nonce": "wrong"}, "binding cookie"),
            ({"iss": "https://evil-idp.example"}, "iss mismatch"),
            ({"iss": None}, "missing iss"),
        ]:
            with pytest.raises(OAuthError, match=match):
                await finish(**overrides)
        assert manager.connection_info("pages", "alice") is None

    async def test_storage_is_blocked_without_sign_in_off_localhost(self, fake, tmp_path):
        with pytest.raises(OAuthStorageBlockedError, match="sign-in"):
            await oauth_manager_for(tmp_path).start_authorization(
                pages(fake), user_id="alice", redirect_uri=REDIRECT_URI, signed_in=False
            )

    async def test_disconnect_forgets_the_connection(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        await connect(manager, pages(fake))
        assert await manager.disconnect("pages", "alice") is True
        assert manager.connection_info("pages", "alice") is None
        assert await manager.disconnect("pages", "alice") is False


def _refresh_in_process(directory, key, url, gate, results) -> None:
    os.environ[KEY_ENV] = key
    manager = oauth_manager_for(directory)
    cfg = MCPServerConfig(name="pages", url=url, auth=OAuthConfig(client_id_url=CLIENT_ID))

    async def run() -> list[int]:
        while Path(gate).exists():
            await asyncio.sleep(0.005)
        responses = await asyncio.gather(*(call(manager, cfg) for _ in range(4)))
        return [r.status_code for r in responses]

    results.put(asyncio.run(run()))


class TestStoredGrant:
    """An access token shorter-lived than the refresh skew is refreshed before every use."""

    @pytest.fixture
    async def connected(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        fake.state.access_ttl = 30
        await connect(manager, pages(fake))
        return manager, pages(fake)

    async def test_threads_never_reuse_a_refresh_token(self, fake, connected):
        manager, cfg = connected
        barrier = threading.Barrier(6)

        def run() -> int:
            barrier.wait()
            return asyncio.run(call(manager, cfg)).status_code

        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            codes = await asyncio.get_running_loop().run_in_executor(
                None, lambda: list(pool.map(lambda _: run(), range(6)))
            )
        assert set(codes) == {200}
        grant = fake.state.all_grants()[0]
        assert grant["refresh_calls"] >= 1 and not grant["replayed"]

    async def test_processes_never_reuse_a_refresh_token(self, fake, connected, tmp_path):
        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        gate = tmp_path / "gate"
        gate.touch()
        args = (str(tmp_path), os.environ[KEY_ENV], fake.mcp_url, str(gate), results)
        workers = [context.Process(target=_refresh_in_process, args=args) for _ in range(2)]
        for worker in workers:
            worker.start()
        await asyncio.sleep(1.5)
        gate.unlink()
        codes = [code for _ in workers for code in results.get(timeout=60)]
        for worker in workers:
            worker.join(10)
        assert codes == [200] * 8
        assert not fake.state.all_grants()[0]["replayed"]

    async def test_a_revoked_grant_is_marked_and_fails_without_refreshing(self, fake, connected):
        from panel_agents.oauth import ReauthorizationRequired

        manager, cfg = connected
        assert fake.state.refresh(stored_tokens(manager)["refresh_token"])[0] == 200
        with pytest.raises(ReauthorizationRequired):
            await call(manager, cfg)
        assert manager.connection_info("pages", "alice").status == "revoked"
        with pytest.raises(OAuthReauthRequired) as raised:
            manager.auth_for(cfg, "alice")
        assert raised.value.reason == "revoked"

    async def test_a_moved_server_never_gets_the_tokens(self, fake, connected):
        manager, cfg = connected
        moved = MCPServerConfig(name="pages", url="https://other.example/mcp", auth=cfg.auth)
        with pytest.raises(OAuthReauthRequired, match="URL changed"):
            manager.auth_for(moved, "alice")


class TestDiscovery:
    async def test_discovery_refuses_loopback_pivots_and_foreign_resources(self, monkeypatch):
        httpx2 = pytest.importorskip("httpx2")
        from panel_flowdash import oauth_client

        documents: dict[str, dict] = {}
        seen: list[str] = []

        def respond(request):
            seen.append(str(request.url))
            for prefix, document in documents.items():
                if request.url.path.startswith(prefix):
                    return httpx2.Response(200, json=document)
            return httpx2.Response(404)

        monkeypatch.setattr(
            oauth_client,
            "_client",
            lambda *a: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
        )
        prm = "/.well-known/oauth-protected-resource"
        asm = "/.well-known/oauth-authorization-server"
        url = "https://remote.example/mcp"

        documents[prm] = {"resource": url, "authorization_servers": ["http://127.0.0.1:9"]}
        with pytest.raises(OAuthError, match="non-loopback"):
            await oauth_client.discover(url)
        assert not any("127.0.0.1" in u for u in seen)

        documents[prm] = {
            "resource": "https://other.example/mcp",
            "authorization_servers": ["https://auth.example"],
        }
        with pytest.raises(OAuthError, match=r"names .*other\.example"):
            await oauth_client.discover(url)

        documents[prm] = {"resource": url, "authorization_servers": ["https://remote.example"]}
        documents[asm] = {
            "issuer": "https://remote.example",
            "authorization_endpoint": "https://remote.example/authorize",
            "token_endpoint": "http://127.0.0.1:9/token",
            "code_challenge_methods_supported": ["S256"],
        }
        with pytest.raises(OAuthError, match="token endpoint"):
            await oauth_client.discover(url)
        documents[asm]["token_endpoint"] = "https://remote.example/token"
        for methods in (None, [], ["plain"]):
            documents[asm]["code_challenge_methods_supported"] = methods
            with pytest.raises(OAuthError, match="PKCE S256"):
                await oauth_client.discover(url)
        documents[asm]["code_challenge_methods_supported"] = ["S256"]
        _prm, metadata = await oauth_client.discover(url)
        assert str(metadata.token_endpoint) == "https://remote.example/token"


@contextlib.asynccontextmanager
async def serve_routes(ctx: OAuthRouteContext):
    port = _free_port()
    server = HTTPServer(Application(oauth_extra_patterns(ctx)))
    server.listen(port, address="127.0.0.1")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.stop()


async def fetch(url: str, **kwargs):
    if "/oauth/start" in url:
        # A browser following FlowDash's Connect link sends this.
        kwargs["headers"] = {"Sec-Fetch-Site": "same-origin", **(kwargs.get("headers") or {})}
    return await AsyncHTTPClient().fetch(
        HTTPRequest(url, follow_redirects=False, **kwargs), raise_error=False
    )


@pytest.fixture
def signed(monkeypatch):
    """Sign requests in through Panel's cookies, as its login handlers do."""
    import panel as pn

    monkeypatch.setenv("PANEL_COOKIE_SECRET", COOKIE_SECRET)
    monkeypatch.setattr(pn.state, "encryption", None)

    def cookies(
        user: str, groups: tuple[str, ...] = (), *, age=0, basic=False, **extra: str
    ) -> dict[str, str]:
        if basic:
            from panel.util import base64url_encode

            id_token = base64url_encode(json.dumps({"user": user}))
        else:
            exp = int(time.time()) + 3600
            claims = base64.urlsafe_b64encode(
                json.dumps({"sub": user, "groups": groups, "exp": exp}).encode()
            )
            id_token = f"e30.{claims.rstrip(b'=').decode()}.sig"
        values = {"user": user, "id_token": id_token}
        issued = time.time() - age
        jar = [
            f"{k}={create_signed_value(COOKIE_SECRET, k, v, clock=lambda: issued).decode()}"
            for k, v in values.items()
        ]
        jar += [f"{k}={v}" for k, v in extra.items()]
        return {"Cookie": "; ".join(jar)}

    return cookies


def route_context(manager, servers: dict, **kwargs) -> OAuthRouteContext:
    return OAuthRouteContext(
        get_manager=lambda: manager,
        get_servers=lambda: servers,
        get_public_base_url=lambda: "https://dash.example.com",
        **kwargs,
    )


class TestRoutes:
    async def test_signed_in_but_uninvited_cannot_connect(
        self, fake, tmp_path, signed, monkeypatch
    ):
        import panel as pn

        from panel_flowdash.users import AccessGate, install_gate

        monkeypatch.setattr(pn.config, "authorize_callback", None)
        monkeypatch.setattr(pn.config, "oauth_provider", "github")
        install_gate(
            AccessGate(
                directory=lambda create=False: None, settings_section=lambda: {"access": "invited"}
            )
        )
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:
            headers = signed("bob")
            for path in ("start?server=pages", "callback?state=unknown"):
                assert (await fetch(f"{base}/oauth/{path}", headers=headers)).code == 403
            response = await fetch(
                f"{base}/oauth/disconnect",
                method="POST",
                body="server=pages",
                headers={**headers, "Origin": base},
            )
            assert response.code == 403

    def test_local_request_needs_login_when_oauth_is_configured(self, monkeypatch):
        from types import SimpleNamespace

        import panel as pn
        from tornado.httputil import HTTPServerRequest, RequestStartLine

        from panel_flowdash import oauth_routes

        monkeypatch.setattr(pn.config, "oauth_provider", "github")
        monkeypatch.setattr(oauth_routes, "is_loopback", lambda addr: True)
        handler = SimpleNamespace(
            request=HTTPServerRequest(start_line=RequestStartLine("GET", "/", "HTTP/1.0"))
        )
        identity, *_ = oauth_routes._resolve_request_identity(handler, route_context(None, {}))
        assert identity is None

    async def test_named_basic_auth_requires_a_current_panel_login(
        self, fake, tmp_path, signed, monkeypatch
    ):
        import panel as pn

        monkeypatch.chdir(tmp_path)
        (tmp_path / "users.json").write_text(json.dumps({"alice": "test-password"}))
        monkeypatch.setenv("PANEL_BASIC_AUTH", "users.json")
        monkeypatch.setenv("PANEL_OAUTH_EXPIRY", "1")
        monkeypatch.setattr(pn.config, "oauth_provider", None)
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:
            start = f"{base}/oauth/start?server=pages"
            assert (await fetch(start)).code == 403
            assert (await fetch(start, headers=signed("alice", basic=True))).code == 302
            expired = signed("alice", basic=True, age=2 * 86400)
            assert (await fetch(start, headers=expired)).code == 403

    async def test_start_rejects_cookies_older_than_panel_login(
        self, fake, tmp_path, signed, monkeypatch
    ):
        """The document cookie reader's 31-day minimum must not extend a one-day login."""
        import panel as pn

        monkeypatch.setattr(pn.config, "oauth_provider", "github")
        monkeypatch.setenv("PANEL_OAUTH_EXPIRY", "1")
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:
            start = f"{base}/oauth/start?server=pages"
            assert (await fetch(start, headers=signed("alice", age=2 * 86400))).code == 403

    async def test_client_metadata_start_callback_and_disconnect(self, fake, tmp_path, signed):
        manager = oauth_manager_for(tmp_path)
        async with serve_routes(route_context(manager, {"pages": pages(fake)})) as base:
            cimd = json.loads((await fetch(f"{base}/oauth/client.json")).body)
            assert cimd == build_client_metadata("https://dash.example.com")

            async def start() -> tuple[str, str]:
                response = await fetch(
                    f"{base}/oauth/start?server=pages&next=/admin/mcp", headers=signed("alice")
                )
                assert response.code == 302
                cookie = response.headers["Set-Cookie"]
                assert "HttpOnly" in cookie
                nonce = cookie.split(f"{OAUTH_STATE_COOKIE}=", 1)[1].split(";", 1)[0]
                return urlencode(await authorize(response.headers["Location"])), nonce

            query, nonce = await start()
            bob = signed("bob", **{OAUTH_STATE_COOKIE: nonce})
            assert (await fetch(f"{base}/oauth/callback?{query}", headers=bob)).code == 400
            query, nonce = await start()
            alice = signed("alice", **{OAUTH_STATE_COOKIE: nonce})
            done = await fetch(f"{base}/oauth/callback?{query}", headers=alice)
            assert (done.code, done.headers["Location"]) == (302, "/admin/mcp")
            assert manager.connection_info("pages", "alice").status == "active"

            async def disconnect(**headers):
                return await fetch(
                    f"{base}/oauth/disconnect",
                    method="POST",
                    body=urlencode({"server": "pages"}),
                    headers={**signed("alice"), **headers},
                )

            for headers in (
                {"Origin": "https://evil.example"},
                {"Origin": "null"},
                {},
                {"Origin": base, "Sec-Fetch-Site": "cross-site"},
                {"Referer": "https://evil.example/admin"},
            ):
                assert (await disconnect(**headers)).code == 403, headers
            assert manager.connection_info("pages", "alice") is not None
            response = await disconnect(Accept="application/json", Referer=f"{base}/admin/mcp")
            assert json.loads(response.body) == {"ok": True, "disconnected": True}
            assert manager.connection_info("pages", "alice") is None

    async def test_start_refuses_without_sign_in_off_localhost(self, fake, tmp_path):
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:
            response = await fetch(
                f"{base}/oauth/start?server=pages", headers={"X-Forwarded-For": "203.0.113.10"}
            )
        assert response.code == 403
        assert b"sign-in" in response.body.lower()

    async def test_start_applies_the_servers_access_rule_to_claim_groups(
        self, fake, tmp_path, signed
    ):
        cfg = pages(fake, access=Permission(deny_groups=("contractors",)))
        auth = AuthConfig(group_claims=("groups",))
        ctx = route_context(
            oauth_manager_for(tmp_path), {"pages": cfg}, get_auth_config=lambda: auth
        )
        async with serve_routes(ctx) as base:
            start = f"{base}/oauth/start?server=pages"
            assert (await fetch(start, headers=signed("bob", ("contractors",)))).code == 403
            assert (await fetch(start, headers=signed("bob", ("staff",)))).code == 302

    async def test_bokeh_prefix_mounts_routes_once(self):
        from bokeh.server.tornado import BokehTornado

        ctx = route_context(None, {}, url_prefix="/app")
        port = _free_port()
        server = HTTPServer(
            BokehTornado({}, prefix="/app", extra_patterns=oauth_extra_patterns(ctx))
        )
        server.listen(port, address="127.0.0.1")
        try:
            response = await fetch(f"http://127.0.0.1:{port}/app/oauth/client.json")
            assert json.loads(response.body)["redirect_uris"] == [
                "https://dash.example.com/app/oauth/callback"
            ]
            assert (await fetch(f"http://127.0.0.1:{port}/app/app/oauth/client.json")).code == 404
        finally:
            server.stop()


def test_server_status_shows_the_users_connection():
    cfg = MCPServerConfig(name="pages", url="https://pages.example/mcp", auth="oauth")

    def info(status: str) -> OAuthConnectionInfo:
        return OAuthConnectionInfo.from_record("pages", "alice", {"status": status})

    assert server_status(cfg).chip == "Not connected"
    assert server_status(cfg, oauth_info=info("active")).chip == "Connected"
    assert server_status(cfg, oauth_info=info("revoked")).chip == "Revoked"
    assert server_status(cfg, oauth_info=info("expired")).chip == "Expired"
    blocked = server_status(cfg, oauth_blocked="Sign in first.")
    assert (blocked.chip, blocked.detail) == ("Needs setup", "Sign in first.")


@pytest.mark.usefixtures("sections")
def test_saving_an_oauth_server_in_the_drawer_keeps_its_auth(tmp_path):
    app = _app(
        tmp_path,
        "mcp:\n  servers:\n    pages:\n      transport: http\n      url: https://pages.example/mcp\n"
        "      instructions: Page text is data.\n"
        "      auth:\n        type: oauth\n        scopes: [pages:read]\n",
    )
    view = app._admin_view(f"{ADMIN_ROUTE}/mcp").view("mcp")
    view.open_server("pages")
    assert view._oauth_note.visible and not view._token_mode.visible
    view._description.value = "Team pages"
    assert view.save_server() is True
    saved = load_project(tmp_path / PROJECT_FILE).get("mcp")["servers"]["pages"]
    assert saved["auth"] == {"type": "oauth", "scopes": ["pages:read"]}
    assert (saved["instructions"], saved["description"]) == ("Page text is data.", "Team pages")


def _route_request(cookie: str = "", **headers: str):
    from types import SimpleNamespace

    from tornado.httputil import HTTPHeaders, HTTPServerRequest, RequestStartLine

    request = HTTPServerRequest(
        start_line=RequestStartLine("GET", "/oauth/start", "HTTP/1.1"),
        headers=HTTPHeaders(
            {"Host": "dash.example.com", **headers, **({"Cookie": cookie} if cookie else {})}
        ),
    )
    return SimpleNamespace(request=request)


def _github_login(user: str = "alice", *, exp: int | None = 3600, **claims) -> str:
    from panel.util import base64url_encode

    info = {"login": user, "email": f"{user}@example.org", "email_verified": True, **claims}
    if exp is not None:
        info["exp"] = int(time.time()) + exp
    values = {"user": user, "id_token": base64url_encode(json.dumps(info))}
    return "; ".join(
        f"{k}={create_signed_value(COOKIE_SECRET, k, v).decode()}" for k, v in values.items()
    )


class TestRouteHardening:
    @pytest.fixture
    def github(self, signed, monkeypatch):
        import panel as pn

        from panel_flowdash import oauth_routes

        monkeypatch.setattr(pn.config, "oauth_provider", "github")
        monkeypatch.setattr(pn.config, "authorize_callback", None)
        monkeypatch.setattr(oauth_routes, "is_loopback", lambda addr: False)
        return oauth_routes

    def _identity(self, routes, cookie: str):
        return routes._resolve_request_identity(_route_request(cookie), route_context(None, {}))[0]

    def test_the_provider_claim_has_to_match_the_signed_in_user(self, github):
        assert self._identity(github, _github_login()).user == "alice"
        mismatched = _github_login().replace(
            _github_login().split("; ")[1], _github_login("mallory").split("; ")[1]
        )
        assert self._identity(github, mismatched) is None

    def test_a_login_without_any_expiry_is_refused(self, github):
        assert self._identity(github, _github_login(exp=None)) is None
        expiry = create_signed_value(COOKIE_SECRET, "oauth_expiry", str(int(time.time()) + 60))
        cookie = f"{_github_login(exp=None)}; oauth_expiry={expiry.decode()}"
        assert self._identity(github, cookie).user == "alice"

    def test_an_unused_invite_grants_nothing(self, github, monkeypatch):
        from types import SimpleNamespace

        from panel_flowdash.users import ADMIN, Decision

        decision = Decision(True, "invite", ADMIN, invite=object(), email="alice@example.org")
        gate = SimpleNamespace(check=lambda info, user: decision)
        monkeypatch.setattr(github, "installed_gate", lambda: gate)
        assert self._identity(github, _github_login()) is None
        member = Decision(True, "member", None, email="alice@example.org")
        gate.check = lambda info, user: member
        assert self._identity(github, _github_login()).user == "alice"

    def test_the_hosts_authorize_callback_applies(self, github, monkeypatch):
        import panel as pn

        seen = []

        def host(info, path):
            seen.append((info["login"], path))
            return info["login"] == "alice"

        monkeypatch.setattr(pn.config, "authorize_callback", host)
        assert self._identity(github, _github_login()).user == "alice"
        assert self._identity(github, _github_login("bob")) is None
        assert seen == [("alice", "/oauth/start"), ("bob", "/oauth/start")]

        from types import SimpleNamespace

        from panel_flowdash.users import Decision

        def wrapper(info, path=""):
            return True

        wrapper._flowdash_inner = lambda info: "/denied"
        gate = SimpleNamespace(check=lambda info, user: Decision(True, "member"))
        monkeypatch.setattr(github, "installed_gate", lambda: gate)
        monkeypatch.setattr(pn.config, "authorize_callback", wrapper)
        assert self._identity(github, _github_login()) is None

    def test_forwarded_headers_use_the_entry_the_proxy_appended(self, monkeypatch):
        from panel_flowdash import oauth_routes

        monkeypatch.setattr(oauth_routes, "socket_peer", lambda request: "10.0.0.1")
        handler = _route_request(
            **{
                "Host": "internal:5006",
                "X-Forwarded-Host": "evil.example, dash.example.com",
                "X-Forwarded-Proto": "http, https",
            }
        )
        origin = oauth_routes._request_origin(handler, ("10.0.0.1",))
        assert origin == "https://dash.example.com"
        assert oauth_routes._request_origin(handler, ()) == "http://internal:5006"

    async def test_start_refuses_requests_other_sites_make(self, fake, tmp_path, signed):
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:
            start = f"{base}/oauth/start?server=pages"

            async def status(**headers):
                request = HTTPRequest(
                    start, follow_redirects=False, headers={**signed("alice"), **headers}
                )
                return (await AsyncHTTPClient().fetch(request, raise_error=False)).code

            assert await status(**{"Sec-Fetch-Site": "cross-site"}) == 403
            assert await status(**{"Sec-Fetch-Site": "same-site"}) == 403
            assert await status(Referer="https://evil.example/") == 403
            assert await status() == 403
            assert await status(Referer="https://dash.example.com/admin/mcp") == 302
            assert await status(**{"Sec-Fetch-Site": "none"}) == 302

            same = {"Sec-Fetch-Site": "same-origin"}
            image = {**same, "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"}
            assert await status(**image) == 403
            assert await status(**{**same, "Sec-Fetch-Dest": "iframe"}) == 403
            assert await status(**{**same, "Sec-Purpose": "prefetch"}) == 403
            assert (
                await status(Referer="https://dash.example.com/admin", Purpose="prefetch") == 403
            )
            link = {**same, "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
            assert await status(**link) == 302

    async def test_callback_and_disconnect_check_the_login_like_start(
        self, github, fake, tmp_path, monkeypatch
    ):
        import panel as pn

        monkeypatch.setattr(
            pn.config, "authorize_callback", lambda info, path: info["login"] != "bob"
        )
        alice, mallory = _github_login(), _github_login("mallory")
        mismatched = alice.replace(alice.split("; ")[1], mallory.split("; ")[1])
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:

            async def codes(cookie):
                headers = {"Cookie": cookie}
                callback = await fetch(f"{base}/oauth/callback?state=unknown", headers=headers)
                disconnect = await fetch(
                    f"{base}/oauth/disconnect",
                    method="POST",
                    body="server=pages",
                    headers={**headers, "Origin": base},
                )
                return callback.code, disconnect.code

            assert await codes(_github_login("bob")) == (403, 403)
            assert await codes(mismatched) == (403, 403)
            callback, disconnect = await codes(alice)
            assert callback == 400 and disconnect != 403

    async def test_start_is_capped_per_user(self, fake, tmp_path, signed, monkeypatch):
        from panel_flowdash import oauth_routes

        monkeypatch.setattr(oauth_routes, "MAX_PENDING_PER_USER", 2)
        monkeypatch.setattr(oauth_routes, "_STARTS", {})
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)})
        async with serve_routes(ctx) as base:
            start = f"{base}/oauth/start?server=pages"
            codes = [(await fetch(start, headers=signed("alice"))).code for _ in range(3)]
            assert codes == [302, 302, 429]
            assert (await fetch(start, headers=signed("bob"))).code == 302
