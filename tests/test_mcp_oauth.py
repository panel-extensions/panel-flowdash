"""Tests for OAuth 2.1 HTTP MCP servers: config, Connect routes, refresh and the Kilo Pages preset.

Everything runs against a local fake authorization server; nothing contacts Kilo or another IdP.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import datetime as dt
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
from tornado.web import Application, RequestHandler

from panel_flowdash.admin.mcp import server_status
from panel_flowdash.auth import AuthConfig
from panel_flowdash.mcp import (
    DEFAULT_KILO_PAGES_ORIGIN,
    KILO_PAGES_DEFAULT_SCOPES,
    KILO_PAGES_READ_ONLY_TOOLS,
    MCPServerConfig,
    OAuthConfig,
    kilo_pages_preset,
    load_mcp,
    resolve_client_headers,
    resolve_http_headers,
    server_configs,
)
from panel_flowdash.oauth import (
    OAUTH_STATE_COOKIE,
    OAuthError,
    OAuthReauthRequired,
    OAuthStorageBlockedError,
    OAuthTransientError,
    build_client_metadata,
    decrypt_json,
    oauth_manager_for,
    oauth_storage_blocked,
    safe_return_to,
)
from panel_flowdash.oauth_routes import OAuthRouteContext, oauth_extra_patterns
from panel_flowdash.project import Project, ProjectError, Section
from panel_flowdash.secret_store import KEY_ENV, fernet_key

pytest.importorskip("cryptography")
pytest.importorskip("sqlalchemy")

CLIENT_ID = "https://dash.example.com/oauth/client.json"
REDIRECT_URI = "https://dash.example.com/oauth/callback"


class FakeAuthorizationServer:
    """An authorization server's state: PKCE codes, rotating refresh tokens, replay revocation.

    A refresh token used again more than ``grace_window`` seconds after it was
    first spent revokes its whole grant, as Kilo does after 30 s.
    """

    def __init__(self, *, access_ttl: int = 600, grace_window: float = 0.0):
        self.access_ttl = access_ttl
        self.grace_window = grace_window
        self.refresh_delay = 0.0
        self.transient_503 = 0
        self.codes: dict[str, dict] = {}
        self.grants: dict[str, dict] = {}
        self.access: dict[str, tuple[str, float]] = {}
        self.refresh_tokens: dict[str, list] = {}
        self.lock = threading.Lock()

    def _issue(self, grant_id: str) -> dict:
        access, refresh = f"at_{secrets.token_hex(12)}", f"rt_{secrets.token_hex(12)}"
        self.access[access] = (grant_id, time.time() + self.access_ttl)
        self.refresh_tokens[refresh] = [grant_id, None]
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
            self.grants[grant_id] = {
                **{k: entry[k] for k in ("principal", "scope")},
                "revoked": False,
                "replay_detected": False,
                "refresh_calls": 0,
                "revoke_calls": 0,
            }
            return 200, self._issue(grant_id)

    def refresh(self, refresh_token: str) -> tuple[int, dict]:
        time.sleep(self.refresh_delay)
        with self.lock:
            if self.transient_503:
                self.transient_503 -= 1
                return 503, {"error": "temporarily_unavailable"}
            entry = self.refresh_tokens.get(refresh_token)
            grant = self.grants.get(entry[0]) if entry else None
            if grant is None or grant["revoked"]:
                return 400, {"error": "invalid_grant"}
            now = time.time()
            if entry[1] is not None and now - entry[1] > self.grace_window:
                grant.update(revoked=True, replay_detected=True)
                return 400, {"error": "invalid_grant", "error_description": "replay"}
            entry[1] = entry[1] or now
            grant["refresh_calls"] += 1
            return 200, self._issue(entry[0])

    def revoke(self, token: str) -> None:
        with self.lock:
            entry = self.refresh_tokens.get(token) or self.access.get(token)
            if entry is not None:
                self.grants[entry[0]]["revoked"] = True
                self.grants[entry[0]]["revoke_calls"] += 1

    def principal(self, token: str) -> str | None:
        with self.lock:
            grant_id, expires = self.access.get(token, (None, 0.0))
            grant = self.grants.get(grant_id)
            if grant is None or grant["revoked"] or time.time() >= expires:
                return None
            return grant["principal"]

    def all_grants(self) -> list[dict]:
        with self.lock:
            return [dict(g) for g in self.grants.values()]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LocalFakeOAuthServer:
    """A Tornado server in a thread serving RFC 9728 and 8414 metadata, /oauth/* and /whoami."""

    def __init__(self, state: FakeAuthorizationServer, *, principal: str = "alice@example.com"):
        self.state = state
        self.principal = principal
        self.port = _free_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.mcp_url = f"{self.origin}/mcp"
        self.whoami_url = f"{self.origin}/whoami"
        self._loop: IOLoop | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> LocalFakeOAuthServer:
        fake, state = self, self.state

        class JSONHandler(RequestHandler):
            def reply(self, status: int, payload: dict) -> None:
                self.set_status(status)
                self.set_header("Content-Type", "application/json")
                self.finish(json.dumps(payload))

        class PRMHandler(JSONHandler):
            def get(self):
                self.reply(
                    200,
                    {
                        "resource": fake.mcp_url,
                        "authorization_servers": [fake.origin],
                        "scopes_supported": list(KILO_PAGES_DEFAULT_SCOPES),
                    },
                )

        class ASMHandler(JSONHandler):
            def get(self):
                self.reply(
                    200,
                    {
                        "issuer": fake.origin,
                        "authorization_endpoint": f"{fake.origin}/oauth/authorize",
                        "token_endpoint": f"{fake.origin}/oauth/token",
                        "revocation_endpoint": f"{fake.origin}/oauth/revoke",
                        "code_challenge_methods_supported": ["S256"],
                        "response_types_supported": ["code"],
                        "authorization_response_iss_parameter_supported": True,
                        "client_id_metadata_document_supported": True,
                    },
                )

        class AuthorizeHandler(RequestHandler):
            def get(self):
                arg = self.get_query_argument
                if arg("code_challenge_method", "") != "S256":
                    self.set_status(400)
                    self.finish("S256 required")
                    return
                code = f"code_{secrets.token_urlsafe(12)}"
                with state.lock:
                    state.codes[code] = {
                        "client_id": arg("client_id"),
                        "redirect_uri": arg("redirect_uri"),
                        "challenge": arg("code_challenge"),
                        "scope": arg("scope", ""),
                        "principal": fake.principal,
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

        class RevokeHandler(RequestHandler):
            def post(self):
                state.revoke(self.get_body_argument("token", ""))

        class WhoAmIHandler(JSONHandler):
            def get(self):
                token = self.request.headers.get("Authorization", "").removeprefix("Bearer ")
                principal = state.principal(token)
                if principal is None:
                    self.reply(401, {"error": "invalid_token"})
                else:
                    self.reply(200, {"principal": principal, "display_name": "Alice Analyst"})

        started = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(asyncio.new_event_loop())
            self._loop = IOLoop.current()
            routes = [
                (r"/\.well-known/oauth-protected-resource/mcp", PRMHandler),
                (r"/\.well-known/oauth-authorization-server", ASMHandler),
                (r"/oauth/authorize", AuthorizeHandler),
                (r"/oauth/token", TokenHandler),
                (r"/oauth/revoke", RevokeHandler),
                (r"/whoami", WhoAmIHandler),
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
        if self._thread is not None:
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
    server = LocalFakeOAuthServer(FakeAuthorizationServer()).start()
    yield server
    server.stop()


def pages(fake: LocalFakeOAuthServer, **kwargs) -> MCPServerConfig:
    return kilo_pages_preset(name="pages", origin=fake.origin, client_id_url=CLIENT_ID, **kwargs)


async def authorize(url: str) -> dict[str, str]:
    """Approve at the fake authorization server; return the callback's query."""
    import httpx2

    async with httpx2.AsyncClient() as client:
        response = await client.get(url)
    return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}


async def connect(manager, cfg, user: str = "alice", **kwargs):
    url, nonce = await manager.start_authorization(
        cfg, user_id=user, redirect_uri=REDIRECT_URI, signed_in=True, **kwargs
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


async def whoami(manager, cfg, user: str = "alice", url: str | None = None):
    """Call the fake's /whoami authenticated by the stored connection."""
    import httpx2

    async with httpx2.AsyncClient(auth=manager.auth_for(cfg, user)) as client:
        return await client.get(url or cfg.url.removesuffix("/mcp") + "/whoami")


def stored_tokens(manager, user: str = "alice") -> dict:
    return decrypt_json(manager.store.get("conn", "pages", user)["secret"])["tokens"]


class TestOAuthConfigAndPreset:
    def test_auth_oauth_shorthand_and_mapping_roundtrip(self, tmp_path):
        project = Project(tmp_path / "flowdash.yaml")
        raw = {
            "servers": {
                "simple": {
                    "transport": "http",
                    "url": "https://mcp.example.com/mcp",
                    "auth": "oauth",
                },
                "custom": {
                    "transport": "http",
                    "url": "https://pages.corp.example/mcp",
                    "preset": "kilo_pages",
                    "auth": {
                        "type": "oauth",
                        "mode": "shared",
                        "scopes": ["pages:read", "offline_access"],
                        "client_id_url": "https://dash.corp.example/oauth/client.json",
                    },
                },
                "legacy": {
                    "transport": "http",
                    "url": "https://legacy.example.com/mcp",
                    "token": "${FLOWDASH_MCP_LEGACY_TOKEN}",
                },
            }
        }
        loaded = load_mcp(Section("mcp", raw, project))
        configs = {cfg.name: cfg for cfg in server_configs(loaded)}

        assert configs["simple"].is_oauth
        assert configs["simple"].auth == OAuthConfig(mode="user")
        assert configs["simple"].to_data()["auth"] == "oauth"

        custom = configs["custom"]
        assert custom.is_oauth
        assert custom.auth is not None
        assert custom.auth.mode == "shared"
        assert custom.auth.scopes == ("pages:read", "offline_access")
        assert custom.auth.client_id_url == "https://dash.corp.example/oauth/client.json"
        assert custom.auth.whoami_url == "https://pages.corp.example/whoami"
        assert custom.auth.grant_lifetime_days == 30.0
        assert custom.auto_approve == KILO_PAGES_READ_ONLY_TOOLS
        assert custom.instructions is not None and "untrusted user data" in custom.instructions
        assert custom.client_headers.get("X-Pages-Driver") == "FlowDash"

        # Existing token config works unchanged.
        legacy = configs["legacy"]
        assert not legacy.is_oauth
        assert resolve_http_headers(legacy, {"FLOWDASH_MCP_LEGACY_TOKEN": "tok-123"}) == {
            "Authorization": "Bearer tok-123"
        }

    def test_rejects_oauth_combined_with_static_token(self, tmp_path):
        project = Project(tmp_path / "flowdash.yaml")
        raw = {
            "servers": {
                "bad": {
                    "transport": "http",
                    "url": "https://mcp.example.com/mcp",
                    "auth": "oauth",
                    "token": "${FLOWDASH_MCP_BAD}",
                }
            }
        }
        with pytest.raises(ProjectError, match="cannot be combined"):
            load_mcp(Section("mcp", raw, project))

    def test_kilo_pages_preset_has_configurable_origin_and_safe_defaults(self):
        cfg = kilo_pages_preset(
            name="corp_pages",
            origin="https://pages.acme.internal:8443",
            client_id_url="https://public.acme.example/oauth/client.json",
        )
        assert cfg.url == "https://pages.acme.internal:8443/mcp"
        assert cfg.auth is not None
        assert cfg.auth.mode == "user"
        assert cfg.auth.whoami_url == "https://pages.acme.internal:8443/whoami"
        assert cfg.auth.client_id_url == "https://public.acme.example/oauth/client.json"
        assert cfg.auth.grant_lifetime_days == 30.0
        assert "pages:share" not in cfg.auth.scopes
        assert "pages:share" in cfg.auth.extra_scopes_on_demand
        # Read-only tools auto-approved; every write/share/delete tool NOT auto-approved.
        for ro in KILO_PAGES_READ_ONLY_TOOLS:
            assert cfg.is_auto_approved(ro) is True
        for mutating in (
            "create_page",
            "edit_page",
            "create_page_asset_upload",
            "manage_page_comment",
            "reply_page_comment",
            "move_page",
            "delete_page",
            "restore_page",
            "purge_page",
            "manage_project",
            "delete_project",
            "manage_access",
        ):
            assert cfg.is_auto_approved(mutating) is False
        assert cfg.instructions is not None
        assert "untrusted user data" in cfg.instructions
        headers = resolve_client_headers(cfg, model_id="openai:gpt-5", agent_label="assistant")
        assert headers["X-Pages-Driver"] == "FlowDash"
        assert headers["X-Pages-Client"].startswith("panel-flowdash/")
        assert headers["X-Pages-Agent"] == "assistant"
        assert headers["X-Pages-Model"] == "openai:gpt-5"

        # Default preset uses documented default origin.
        default_cfg = kilo_pages_preset()
        assert default_cfg.url == f"{DEFAULT_KILO_PAGES_ORIGIN}/mcp"


# ---------------------------------------------------------------------------
# 2. Storage Guard Without Sign-In
# ---------------------------------------------------------------------------


class TestStorageBlockedPolicy:
    def test_refuses_per_user_oauth_without_sign_in_on_non_localhost(self):
        reason = oauth_storage_blocked(signed_in=False, is_local=False)
        assert reason is not None
        assert "sign-in" in reason.lower()

    def test_allows_localhost_without_sign_in(self):
        assert oauth_storage_blocked(signed_in=False, is_local=True) is None

    def test_requires_secret_key_when_signed_in(self, monkeypatch):
        monkeypatch.delenv(KEY_ENV, raising=False)
        reason = oauth_storage_blocked(signed_in=True, is_local=False)
        assert reason is not None
        assert KEY_ENV in reason

        monkeypatch.setenv(KEY_ENV, fernet_key())
        assert oauth_storage_blocked(signed_in=True, is_local=False) is None

    def test_safe_return_to_blocks_open_redirects(self):
        assert safe_return_to("/admin/mcp") == "/admin/mcp"
        assert safe_return_to("/data/integrations?tab=mcp") == "/data/integrations?tab=mcp"
        assert safe_return_to("//evil.example/steal") == "/admin/mcp"
        assert safe_return_to("https://evil.example/steal") == "/admin/mcp"
        assert safe_return_to("/\\evil.example") == "/admin/mcp"


class TestConnect:
    async def test_connect_checks_pkce_and_stores_encrypted_tokens(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        url, nonce = await manager.start_authorization(
            cfg, user_id="alice", redirect_uri=REDIRECT_URI, return_to="/data", signed_in=True
        )
        params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert params["code_challenge_method"] == "S256"
        assert params["client_id"] == CLIENT_ID
        assert params["resource"] == fake.mcp_url
        query = await authorize(url)

        # The fake checks the verifier against the challenge: another verifier is refused.
        pending = manager.store.get("state", hashlib.sha256(query["state"].encode()).hexdigest())
        verifier = decrypt_json(pending["verifier"])
        assert fake.state.exchange_code(query["code"], CLIENT_ID, REDIRECT_URI, "x" * 43)[0] == 400
        query = await authorize(url)

        info, return_to = await manager.finish_authorization(
            state=query["state"],
            code=query["code"],
            iss=query["iss"],
            user_id="alice",
            cookie_nonce=nonce,
            signed_in=True,
        )
        assert return_to == "/data"
        assert (info.status, info.generation) == ("active", 1)
        assert info.account_label == "Alice Analyst (alice@example.com)"
        assert 29.9 < info.days_until_expiry() <= 30
        token = stored_tokens(manager)["access_token"]
        raw = (tmp_path / ".flowdash" / "oauth.db").read_bytes()
        assert token.encode() not in raw and verifier.encode() not in raw
        assert (await whoami(manager, cfg)).status_code == 200

        with pytest.raises(OAuthError, match="already used"):
            await manager.finish_authorization(
                state=query["state"],
                code=query["code"],
                iss=query["iss"],
                user_id="alice",
                cookie_nonce=nonce,
                signed_in=True,
            )

    async def test_callback_rejects_wrong_state_user_cookie_and_issuer(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)

        async def finish(**overrides):
            url, nonce = await manager.start_authorization(
                cfg, user_id="alice", redirect_uri=REDIRECT_URI, signed_in=True
            )
            query = await authorize(url)
            kwargs = {
                "state": query["state"],
                "code": query["code"],
                "iss": query["iss"],
                "user_id": "alice",
                "cookie_nonce": nonce,
                "signed_in": True,
                **overrides,
            }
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
        manager = oauth_manager_for(tmp_path)
        with pytest.raises(OAuthStorageBlockedError, match="sign-in"):
            await manager.start_authorization(
                pages(fake), user_id="alice", redirect_uri=REDIRECT_URI, signed_in=False
            )

    async def test_only_configured_extra_scopes_may_be_requested(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        with pytest.raises(OAuthError, match="not allowed"):
            await manager.start_authorization(
                cfg,
                user_id="alice",
                redirect_uri=REDIRECT_URI,
                extra_scopes=["admin"],
                signed_in=True,
            )
        url, _nonce = await manager.start_authorization(
            cfg,
            user_id="alice",
            redirect_uri=REDIRECT_URI,
            extra_scopes=["pages:share"],
            signed_in=True,
        )
        assert "pages:share" in parse_qs(urlsplit(url).query)["scope"][0].split()

    async def test_reconnecting_advances_the_generation(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        fake.state.access_ttl = 30
        assert (await connect(manager, cfg))[0].generation == 1
        assert (await whoami(manager, cfg)).status_code == 200
        assert manager.connection_info("pages", "alice").generation == 2
        assert (await connect(manager, cfg))[0].generation == 3

    async def test_disconnect_revokes_the_grant(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        await connect(manager, pages(fake))
        assert await manager.disconnect("pages", "alice") is True
        assert manager.connection_info("pages", "alice") is None
        assert fake.state.all_grants()[0]["revoke_calls"] == 1
        assert await manager.disconnect("pages", "alice") is False


def _refresh_in_process(directory, key, origin, gate, results) -> None:
    os.environ[KEY_ENV] = key
    manager = oauth_manager_for(directory)
    cfg = kilo_pages_preset(name="pages", origin=origin, client_id_url=CLIENT_ID)

    async def run() -> list[int]:
        while Path(gate).exists():
            await asyncio.sleep(0.005)
        responses = await asyncio.gather(*(whoami(manager, cfg) for _ in range(4)))
        return [r.status_code for r in responses]

    results.put(asyncio.run(run()))


class TestSingleFlightRefresh:
    """An access token shorter-lived than the refresh skew is refreshed before every use."""

    @pytest.fixture
    async def connected(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        fake.state.access_ttl = 30
        await connect(manager, cfg)
        return manager, cfg

    async def test_coroutines_beyond_the_thread_pool_refresh_once(self, fake, connected):
        manager, cfg = connected
        asyncio.get_running_loop().set_default_executor(
            concurrent.futures.ThreadPoolExecutor(max_workers=2)
        )
        responses = await asyncio.wait_for(
            asyncio.gather(*(whoami(manager, cfg) for _ in range(12))), 30
        )
        assert {r.status_code for r in responses} == {200}
        grant = fake.state.all_grants()[0]
        assert (grant["refresh_calls"], grant["replay_detected"]) == (1, False)

    async def test_threads_never_reuse_a_refresh_token(self, fake, connected):
        manager, cfg = connected
        barrier = threading.Barrier(6)

        def call() -> int:
            barrier.wait()
            return asyncio.run(whoami(manager, cfg)).status_code

        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            codes = await asyncio.get_running_loop().run_in_executor(
                None, lambda: list(pool.map(lambda _: call(), range(6)))
            )
        assert set(codes) == {200}
        grant = fake.state.all_grants()[0]
        assert not grant["replay_detected"] and not grant["revoked"]
        assert grant["refresh_calls"] >= 1

    async def test_processes_never_reuse_a_refresh_token(self, fake, connected, tmp_path):
        context = multiprocessing.get_context("spawn")
        results = context.Queue()
        gate = tmp_path / "gate"
        gate.touch()
        workers = [
            context.Process(
                target=_refresh_in_process,
                args=(str(tmp_path), os.environ[KEY_ENV], fake.origin, str(gate), results),
            )
            for _ in range(2)
        ]
        for worker in workers:
            worker.start()
        await asyncio.sleep(1.5)
        gate.unlink()
        codes = [code for _ in workers for code in results.get(timeout=60)]
        for worker in workers:
            worker.join(10)
        assert codes == [200] * 8
        grant = fake.state.all_grants()[0]
        assert not grant["replay_detected"] and not grant["revoked"]

    async def test_a_cancelled_waiter_does_not_keep_the_lease(self, fake, connected):
        manager, cfg = connected
        fake.state.refresh_delay = 0.5
        holder = asyncio.create_task(whoami(manager, cfg))
        await asyncio.sleep(0.1)
        waiter = asyncio.create_task(whoami(manager, cfg))
        await asyncio.sleep(0.1)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert (await holder).status_code == 200
        fake.state.refresh_delay = 0
        response = await asyncio.wait_for(whoami(manager, cfg), 5)
        assert response.status_code == 200

    async def test_a_replayed_refresh_token_revokes_and_fails_fast(self, fake, connected):
        manager, cfg = connected
        # Another client spent the stored refresh token, so the next refresh replays it.
        assert fake.state.refresh(stored_tokens(manager)["refresh_token"])[0] == 200
        with pytest.raises(OAuthReauthRequired) as raised:
            await whoami(manager, cfg)
        assert raised.value.reason == "revoked"
        assert manager.connection_info("pages", "alice").status == "revoked"
        calls = fake.state.all_grants()[0]["refresh_calls"]
        with pytest.raises(OAuthReauthRequired):
            await whoami(manager, cfg)
        assert fake.state.all_grants()[0]["refresh_calls"] == calls

    async def test_a_transient_failure_keeps_the_grant(self, fake, connected):
        manager, cfg = connected
        refresh_token = stored_tokens(manager)["refresh_token"]
        fake.state.transient_503 = 1
        with pytest.raises(OAuthTransientError, match="503"):
            await whoami(manager, cfg)
        assert stored_tokens(manager)["refresh_token"] == refresh_token
        assert (await whoami(manager, cfg)).status_code == 200

    async def test_a_rejected_token_is_refreshed_once(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        await connect(manager, cfg)
        fake.state.access.clear()
        assert (await whoami(manager, cfg)).status_code == 200
        assert fake.state.all_grants()[0]["refresh_calls"] == 1

    async def test_an_expired_grant_needs_reconnecting(self, fake, connected):
        manager, cfg = connected

        def expire(data):
            data["grant_expires_at"] = dt.datetime(2000, 1, 1, tzinfo=dt.UTC).isoformat()
            return data

        manager.store.update("conn", "pages", "alice", expire)
        with pytest.raises(OAuthReauthRequired) as raised:
            manager.auth_for(cfg, "alice")
        assert raised.value.reason == "expired"
        assert manager.connection_info("pages", "alice").status == "expired"

    async def test_tokens_never_go_to_another_origin(self, fake, connected):
        manager, cfg = connected
        moved = kilo_pages_preset(name="pages", origin="https://other.example")
        with pytest.raises(OAuthReauthRequired, match="URL changed"):
            manager.auth_for(moved, "alice")
        with pytest.raises(OAuthReauthRequired, match="origin"):
            await whoami(manager, cfg, url="https://other.example/whoami")


class TestDiscovery:
    async def test_discovery_refuses_loopback_pivots_and_foreign_resources(self, monkeypatch):
        httpx2 = pytest.importorskip("httpx2")
        from panel_flowdash import oauth_client

        documents: dict[str, dict] = {}
        seen: list[str] = []

        def respond(request):
            seen.append(str(request.url))
            for suffix, document in documents.items():
                if request.url.path.startswith(suffix):
                    return httpx2.Response(200, json=document)
            return httpx2.Response(404)

        monkeypatch.setattr(
            oauth_client,
            "_client",
            lambda *a: httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
        )
        prm = "/.well-known/oauth-protected-resource"
        asm = "/.well-known/oauth-authorization-server"

        documents[prm] = {
            "resource": "https://remote.example/mcp",
            "authorization_servers": ["http://127.0.0.1:9"],
        }
        with pytest.raises(OAuthError, match="non-loopback"):
            await oauth_client.discover("https://remote.example/mcp")
        assert not any("127.0.0.1" in url for url in seen)

        documents[prm] = {
            "resource": "https://other.example/mcp",
            "authorization_servers": ["https://auth.example"],
        }
        with pytest.raises(OAuthError, match=r"names .*other\.example"):
            await oauth_client.discover("https://remote.example/mcp")

        documents[prm] = {
            "resource": "https://remote.example/mcp",
            "authorization_servers": ["https://remote.example"],
        }
        documents[asm] = {
            "issuer": "https://remote.example",
            "authorization_endpoint": "https://remote.example/authorize",
            "token_endpoint": "http://127.0.0.1:9/token",
        }
        with pytest.raises(OAuthError, match="token endpoint"):
            await oauth_client.discover("https://remote.example/mcp")

        documents[asm]["token_endpoint"] = "https://remote.example/token"
        _prm, metadata = await oauth_client.discover("https://remote.example/mcp")
        assert str(metadata.token_endpoint) == "https://remote.example/token"


@contextlib.asynccontextmanager
async def serve_routes(ctx: OAuthRouteContext, **settings):
    port = _free_port()
    server = HTTPServer(Application(oauth_extra_patterns(ctx), **settings))
    server.listen(port, address="127.0.0.1")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.stop()


async def fetch(url: str, **kwargs):
    request = HTTPRequest(url, follow_redirects=False, **kwargs)
    return await AsyncHTTPClient().fetch(request, raise_error=False)


def route_context(manager, servers: dict, user: str | None = "alice", **kwargs):
    async def resolve_user(_handler):
        return user, user is not None

    return OAuthRouteContext(
        get_manager=lambda: manager,
        get_servers=lambda: servers,
        resolve_request_user=resolve_user,
        **kwargs,
    )


class TestTornadoOAuthRoutes:
    async def test_client_metadata_start_callback_and_disconnect(self, fake, tmp_path):
        manager = oauth_manager_for(tmp_path)
        cfg = pages(fake)
        users = {"user": "alice"}

        async def resolve_user(_handler):
            return users["user"], True

        ctx = OAuthRouteContext(
            get_manager=lambda: manager,
            get_servers=lambda: {"pages": cfg},
            get_public_base_url=lambda: "https://dash.example.com",
            resolve_request_user=resolve_user,
        )
        async with serve_routes(ctx) as base:
            cimd = json.loads((await fetch(f"{base}/oauth/client.json")).body)
            assert cimd == build_client_metadata("https://dash.example.com")

            async def start() -> tuple[str, str]:
                response = await fetch(f"{base}/oauth/start?server=pages&next=/admin/mcp")
                assert response.code == 302
                cookie = response.headers["Set-Cookie"]
                assert "HttpOnly" in cookie
                nonce = cookie.split(f"{OAUTH_STATE_COOKIE}=", 1)[1].split(";", 1)[0]
                return urlencode(await authorize(response.headers["Location"])), nonce

            query, nonce = await start()
            users["user"] = "bob"
            cookie = {"Cookie": f"{OAUTH_STATE_COOKIE}={nonce}"}
            assert (await fetch(f"{base}/oauth/callback?{query}", headers=cookie)).code == 400
            users["user"] = "alice"
            query, nonce = await start()
            cookie = {"Cookie": f"{OAUTH_STATE_COOKIE}={nonce}"}
            done = await fetch(f"{base}/oauth/callback?{query}", headers=cookie)
            assert (done.code, done.headers["Location"]) == (302, "/admin/mcp")
            assert manager.connection_info("pages", "alice").status == "active"

            async def disconnect(**headers):
                body = urlencode({"server": "pages"})
                return await fetch(
                    f"{base}/oauth/disconnect", method="POST", body=body, headers=headers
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
            assert fake.state.all_grants()[-1]["revoke_calls"] == 1

    async def test_start_refuses_without_sign_in_off_localhost(self, fake, tmp_path):
        ctx = route_context(oauth_manager_for(tmp_path), {"pages": pages(fake)}, user=None)
        async with serve_routes(ctx) as base:
            response = await fetch(
                f"{base}/oauth/start?server=pages", headers={"X-Forwarded-For": "203.0.113.10"}
            )
        assert response.code == 403
        assert b"sign-in" in response.body.lower()

    async def test_start_applies_id_token_claim_groups(self, fake, tmp_path, monkeypatch):
        import panel as pn
        from tornado.web import create_signed_value

        from panel_flowdash.auth import Permission

        monkeypatch.setattr(pn.state, "encryption", None)
        secret = "test-oidc-cookie-secret"
        seen: list[dict] = []

        def cookie(groups: list[str]) -> dict[str, str]:
            claims = json.dumps({"sub": "bob", "groups": groups}).encode()
            body = base64.urlsafe_b64encode(claims).rstrip(b"=").decode()
            token = create_signed_value(secret, "id_token", f"e30.{body}.sig").decode()
            return {"Cookie": f"id_token={token}"}

        oauth = OAuthConfig(client_id_url=CLIENT_ID)
        servers = {
            "restricted": MCPServerConfig(
                name="restricted",
                transport="http",
                url=fake.mcp_url,
                auth=oauth,
                access=Permission(deny_groups=("contractors",)),
            ),
            "shared": MCPServerConfig(
                name="shared",
                transport="http",
                url=fake.mcp_url,
                auth=OAuthConfig(mode="shared", client_id_url=CLIENT_ID),
            ),
        }
        auth = AuthConfig(
            admin_groups=("admins",),
            group_claims=("groups",),
            resolve_groups=lambda identity: seen.append(dict(identity.user_info)),
        )
        ctx = route_context(
            oauth_manager_for(tmp_path), servers, user="bob", get_auth_config=lambda: auth
        )
        async with serve_routes(ctx, cookie_secret=secret) as base:
            start = f"{base}/oauth/start?server="
            assert (await fetch(start + "restricted", headers=cookie(["contractors"]))).code == 403
            assert seen[-1]["groups"] == ["contractors"]
            assert (await fetch(start + "shared", headers=cookie(["contractors"]))).code == 403
            assert (await fetch(start + "shared", headers=cookie(["admins"]))).code == 302

    async def test_bokeh_prefix_mounts_routes_once(self, tmp_path):
        from bokeh.server.tornado import BokehTornado

        ctx = route_context(
            None, {}, get_public_base_url=lambda: "https://dash.example.com", url_prefix="/app"
        )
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
            assert "public" in response.headers["Cache-Control"]
            assert (await fetch(f"http://127.0.0.1:{port}/app/app/oauth/client.json")).code == 404
        finally:
            server.stop()

    async def test_client_metadata_from_the_host_header_is_not_cached(self, tmp_path):
        ctx = route_context(None, {}, allow_http_client_metadata=True)
        async with serve_routes(ctx) as base:
            response = await fetch(f"{base}/oauth/client.json")
        assert response.code == 200
        assert "no-store" in response.headers["Cache-Control"]
        assert response.headers["Vary"] == "Host"


class TestSettingsAndConfig:
    def test_server_status_shows_connection_expiry_and_revocation(self):
        from panel_flowdash.oauth import OAuthConnectionInfo

        cfg = kilo_pages_preset(origin="https://pages.acme.example")
        now = dt.datetime.now(dt.UTC)

        def info(status: str = "active", days: float = 25) -> OAuthConnectionInfo:
            record = {
                "status": status,
                "principal": "alice@acme.example",
                "display_name": "Alice",
                "authorized_at": now.isoformat(),
                "grant_expires_at": (now + dt.timedelta(days=days)).isoformat(),
            }
            return OAuthConnectionInfo.from_record("pages", "alice", record)

        assert server_status(cfg, oauth_info=None).chip == "Not connected"
        connected = server_status(cfg, oauth_info=info())
        assert connected.chip == "Connected"
        assert "Alice (alice@acme.example)" in connected.detail
        assert "expires in 25 days" in connected.detail
        expiring = server_status(cfg, oauth_info=info(days=5))
        assert (expiring.chip, expiring.tone) == ("Expiring soon", "warning")
        revoked = server_status(cfg, oauth_info=info("revoked"))
        assert (revoked.chip, revoked.error) == ("Revoked", True)
        blocked = server_status(cfg, oauth_blocked="Sign in required")
        assert blocked.chip == "Needs setup" and "Sign in required" in blocked.detail

    def test_client_metadata_document(self):
        assert build_client_metadata(
            "https://dash.example.com", client_name="Acme", prefix="/app"
        ) == {
            "client_id": "https://dash.example.com/app/oauth/client.json",
            "client_name": "Acme",
            "redirect_uris": ["https://dash.example.com/app/oauth/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }

    def test_connect_url_carries_the_session_prefix(self, tmp_path):
        import panel as pn
        from panel.util import edit_readonly

        from panel_flowdash.admin.mcp import MCPSettings

        settings = MCPSettings(Project(tmp_path / "flowdash.yaml"))
        previous = pn.state._base_url
        try:
            with edit_readonly(pn.state):
                pn.state._base_url = "/app/"
            url = settings._oauth_connect_url("pages")
        finally:
            with edit_readonly(pn.state):
                pn.state._base_url = previous
        assert url.startswith("/app/oauth/start?")
        assert parse_qs(urlsplit(url).query) == {"server": ["pages"], "next": ["/app/admin/mcp"]}

    def test_moving_a_server_to_another_origin_drops_its_whoami_url(self, tmp_path):
        from panel_flowdash.admin.mcp import MCPSettings
        from panel_flowdash.project import load_project

        (tmp_path / "flowdash.yaml").write_text(
            "mcp:\n"
            "  servers:\n"
            "    custom:\n"
            "      transport: http\n"
            "      url: https://old.example/mcp\n"
            "      auth:\n"
            "        type: oauth\n"
            "        whoami_url: https://old.example/whoami\n"
        )
        settings = MCPSettings(load_project(tmp_path / "flowdash.yaml"))
        settings._build_drawer()
        settings.open_server("custom")
        settings._url.value = "https://new.example/mcp"
        _name, payload, problems = settings._drawer_payload()
        assert problems == []
        assert payload["auth"] == "oauth"

    def test_whoami_url_rejects_non_loopback_http(self, tmp_path):
        with pytest.raises(ValueError, match="https://"):
            OAuthConfig(whoami_url="http://remote.example/whoami")
        assert OAuthConfig(whoami_url="https://remote.example/whoami").whoami_url == (
            "https://remote.example/whoami"
        )
        assert OAuthConfig(whoami_url="http://127.0.0.1:8000/whoami").whoami_url == (
            "http://127.0.0.1:8000/whoami"
        )
        project = Project(tmp_path / "flowdash.yaml")
        raw = {
            "servers": {
                "bad": {
                    "transport": "http",
                    "url": "https://remote.example/mcp",
                    "auth": {"type": "oauth", "whoami_url": "http://remote.example/whoami"},
                }
            }
        }
        with pytest.raises(ProjectError, match="whoami_url"):
            load_mcp(Section("mcp", raw, project))

    def test_kilo_pages_preset_preserves_path_prefix_consistently(self):
        cfg = kilo_pages_preset(origin="https://pages.acme.example/team")
        assert cfg.url == "https://pages.acme.example/team/mcp"
        assert cfg.auth is not None
        assert cfg.auth.whoami_url == "https://pages.acme.example/team/whoami"

        yaml_cfgs = {
            c.name: c
            for c in server_configs(
                {
                    "servers": {
                        "pages": {
                            "transport": "http",
                            "preset": "kilo_pages",
                            "url": "https://pages.acme.example/team/mcp",
                            "auth": "oauth",
                        }
                    }
                }
            )
        }
        assert yaml_cfgs["pages"].auth is not None
        assert yaml_cfgs["pages"].auth.whoami_url == "https://pages.acme.example/team/whoami"
