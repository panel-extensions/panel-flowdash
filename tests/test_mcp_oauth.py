"""Tests for OAuth 2.1 HTTP MCP servers: discovery, PKCE, Tornado routes, single-flight refresh and Kilo preset.

Runs 100% offline against a local fake OAuth 2.1 authorization server (never contacts Kilo
or any external IdP). Tests both SQLite WAL + file-lock and SQLAlchemy DB-lease stores,
multi-threaded and multi-process concurrent refreshes, callback security and storage guards.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import json
import multiprocessing
import secrets
import socket
import sqlite3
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
    OAuthTokenManager,
    OAuthTransientError,
    SQLiteOAuthStore,
    build_client_metadata,
    oauth_storage_blocked,
    pkce_s256_challenge,
    safe_return_to,
)
from panel_flowdash.oauth_routes import OAuthRouteContext, oauth_extra_patterns
from panel_flowdash.project import Project, ProjectError, Section
from panel_flowdash.secret_store import KEY_ENV, fernet_key

pytest.importorskip("cryptography")


# ---------------------------------------------------------------------------
# Local SQLite-backed Fake OAuth 2.1 Authorization Server (PKCE + Rotation + 30s Replay Rule)
# ---------------------------------------------------------------------------


class FakeOAuthServerState:
    """SQLite-backed authorization server state shared safely across threads and OS processes."""

    def __init__(
        self,
        db_path: Path,
        *,
        access_ttl: float = 10.0,
        grace_window: float = 0.25,
        grant_ttl: float = 3600.0,
        refresh_delay: float = 0.03,
        transient_503_count: int = 0,
    ):
        self.db_path = Path(db_path)
        self.access_ttl = access_ttl
        self.grace_window = grace_window
        self.grant_ttl = grant_ttl
        self.refresh_delay = refresh_delay
        self._init_db(transient_503_count)

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
        finally:
            conn.close()

    def _init_db(self, transient_503_count: int) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS auth_codes (
                    code TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    code_challenge TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    principal TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS grants (
                    grant_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    principal TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    authorized_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    replay_detected INTEGER NOT NULL DEFAULT 0,
                    refresh_calls INTEGER NOT NULL DEFAULT 0,
                    revoke_calls INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS access_tokens (
                    token TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS refresh_tokens (
                    token TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL,
                    spent_at REAL
                );
                CREATE TABLE IF NOT EXISTS server_flags (
                    key TEXT PRIMARY KEY,
                    val INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT OR REPLACE INTO server_flags (key, val) VALUES ('transient_503', ?)",
                (transient_503_count,),
            )

    def set_transient_503(self, count: int) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR REPLACE INTO server_flags (key, val) VALUES ('transient_503', ?)",
                (count,),
            )
            conn.execute("COMMIT")

    def create_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        scope: str,
        principal: str = "alice@example.com",
        display_name: str = "Alice Analyst",
    ) -> str:
        code = f"code_{secrets.token_urlsafe(12)}"
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO auth_codes (code, client_id, redirect_uri, code_challenge, scope, principal, display_name)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (code, client_id, redirect_uri, code_challenge, scope, principal, display_name),
            )
            conn.execute("COMMIT")
        return code

    def exchange_code(
        self, *, code: str, client_id: str, redirect_uri: str, code_verifier: str
    ) -> tuple[int, dict]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT client_id, redirect_uri, code_challenge, scope, principal, display_name, used
                FROM auth_codes WHERE code = ?
                """,
                (code,),
            ).fetchone()
            if row is None or row[6]:
                conn.execute("ROLLBACK")
                return 400, {"error": "invalid_grant", "error_description": "Unknown or used code"}
            exp_client, exp_redirect, exp_challenge, scope, principal, display_name, _used = row
            if client_id != exp_client or redirect_uri != exp_redirect:
                conn.execute("ROLLBACK")
                return 400, {
                    "error": "invalid_grant",
                    "error_description": "Client/redirect mismatch",
                }
            expected = (
                base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            if expected != exp_challenge:
                conn.execute("ROLLBACK")
                return 400, {
                    "error": "invalid_grant",
                    "error_description": "PKCE verification failed",
                }
            conn.execute("UPDATE auth_codes SET used = 1 WHERE code = ?", (code,))
            now = time.time()
            grant_id = f"g_{secrets.token_hex(6)}"
            access = f"at_{secrets.token_hex(12)}"
            refresh = f"rt_{secrets.token_hex(12)}"
            conn.execute(
                """
                INSERT INTO grants (grant_id, client_id, principal, display_name, scope, authorized_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (grant_id, client_id, principal, display_name, scope, now, now + self.grant_ttl),
            )
            conn.execute(
                "INSERT INTO access_tokens (token, grant_id, expires_at) VALUES (?, ?, ?)",
                (access, grant_id, now + self.access_ttl),
            )
            conn.execute(
                "INSERT INTO refresh_tokens (token, grant_id, spent_at) VALUES (?, ?, NULL)",
                (refresh, grant_id),
            )
            conn.execute("COMMIT")
            return 200, {
                "token_type": "Bearer",
                "access_token": access,
                "refresh_token": refresh,
                "expires_in": self.access_ttl,
                "scope": scope,
            }

    def refresh(self, *, refresh_token: str, client_id: str) -> tuple[int, dict]:
        if self.refresh_delay:
            time.sleep(self.refresh_delay)
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            flag = conn.execute(
                "SELECT val FROM server_flags WHERE key = 'transient_503'"
            ).fetchone()
            if flag and flag[0] > 0:
                conn.execute("UPDATE server_flags SET val = val - 1 WHERE key = 'transient_503'")
                conn.execute("COMMIT")
                return 503, {"error": "temporarily_unavailable"}

            row = conn.execute(
                "SELECT grant_id, spent_at FROM refresh_tokens WHERE token = ?",
                (refresh_token,),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK")
                return 400, {
                    "error": "invalid_grant",
                    "error_description": "Unknown refresh token",
                }
            grant_id, spent_at = row
            grant = conn.execute(
                "SELECT client_id, scope, expires_at, revoked FROM grants WHERE grant_id = ?",
                (grant_id,),
            ).fetchone()
            if grant is None or grant[3] or grant[0] != client_id:
                conn.execute("ROLLBACK")
                return 400, {"error": "invalid_grant", "error_description": "Grant revoked"}
            if now >= grant[2]:
                conn.execute("UPDATE grants SET revoked = 1 WHERE grant_id = ?", (grant_id,))
                conn.execute("COMMIT")
                return 400, {"error": "invalid_grant", "error_description": "Grant expired"}

            if spent_at is not None:
                if (now - spent_at) > self.grace_window:
                    conn.execute(
                        "UPDATE grants SET revoked = 1, replay_detected = 1 WHERE grant_id = ?",
                        (grant_id,),
                    )
                    conn.execute("COMMIT")
                    return 400, {
                        "error": "invalid_grant",
                        "error_description": "Refresh token replay detected; grant revoked",
                    }
            else:
                conn.execute(
                    "UPDATE refresh_tokens SET spent_at = ? WHERE token = ?",
                    (now, refresh_token),
                )

            new_access = f"at_{secrets.token_hex(12)}"
            new_refresh = f"rt_{secrets.token_hex(12)}"
            conn.execute(
                "INSERT INTO access_tokens (token, grant_id, expires_at) VALUES (?, ?, ?)",
                (new_access, grant_id, now + self.access_ttl),
            )
            conn.execute(
                "INSERT INTO refresh_tokens (token, grant_id, spent_at) VALUES (?, ?, NULL)",
                (new_refresh, grant_id),
            )
            conn.execute(
                "UPDATE grants SET refresh_calls = refresh_calls + 1 WHERE grant_id = ?",
                (grant_id,),
            )
            conn.execute("COMMIT")
            return 200, {
                "token_type": "Bearer",
                "access_token": new_access,
                "refresh_token": new_refresh,
                "expires_in": self.access_ttl,
                "scope": grant[1],
            }

    def revoke(self, *, token: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT grant_id FROM refresh_tokens WHERE token = ?", (token,)
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT grant_id FROM access_tokens WHERE token = ?", (token,)
                ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE grants SET revoked = 1, revoke_calls = revoke_calls + 1 WHERE grant_id = ?",
                    (row[0],),
                )
            conn.execute("COMMIT")

    def validate_access_token(self, token: str) -> dict | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT g.grant_id, g.principal, g.display_name, g.revoked, g.expires_at, a.expires_at
                FROM access_tokens a
                JOIN grants g ON g.grant_id = a.grant_id
                WHERE a.token = ?
                """,
                (token,),
            ).fetchone()
            if row is None:
                return None
            grant_id, principal, display_name, revoked, grant_exp, tok_exp = row
            if revoked or now >= grant_exp or now >= tok_exp:
                return None
            return {"grant_id": grant_id, "principal": principal, "display_name": display_name}

    def all_grants(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT grant_id, revoked, replay_detected, refresh_calls, revoke_calls FROM grants"
            ).fetchall()
            return [
                {
                    "grant_id": r[0],
                    "revoked": r[1],
                    "replay_detected": r[2],
                    "refresh_calls": r[3],
                    "revoke_calls": r[4],
                }
                for r in rows
            ]


class LocalFakeOAuthServer:
    """Real local Tornado HTTP server exposing RFC 9728, RFC 8414, /oauth/* and /whoami."""

    def __init__(self, state: FakeOAuthServerState, *, principal: str = "alice@example.com"):
        self.state = state
        self.principal = principal
        self.port = self._free_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.mcp_url = f"{self.origin}/mcp"
        self.whoami_url = f"{self.origin}/whoami"
        self._loop: IOLoop | None = None
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._started = threading.Event()

    @staticmethod
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def start(self) -> LocalFakeOAuthServer:
        server_ref = self

        class PRMHandler(RequestHandler):
            def get(self):
                self.set_header("Content-Type", "application/json")
                self.finish(
                    json.dumps(
                        {
                            "resource": server_ref.mcp_url,
                            "authorization_servers": [server_ref.origin],
                            "scopes_supported": list(KILO_PAGES_DEFAULT_SCOPES),
                        }
                    )
                )

        class ASMHandler(RequestHandler):
            def get(self):
                self.set_header("Content-Type", "application/json")
                self.finish(
                    json.dumps(
                        {
                            "issuer": server_ref.origin,
                            "authorization_endpoint": f"{server_ref.origin}/oauth/authorize",
                            "token_endpoint": f"{server_ref.origin}/oauth/token",
                            "revocation_endpoint": f"{server_ref.origin}/oauth/revoke",
                            "code_challenge_methods_supported": ["S256"],
                            "grant_types_supported": ["authorization_code", "refresh_token"],
                            "response_types_supported": ["code"],
                            "token_endpoint_auth_methods_supported": ["none"],
                            "authorization_response_iss_parameter_supported": True,
                            "client_id_metadata_document_supported": True,
                        }
                    )
                )

        class AuthorizeHandler(RequestHandler):
            def get(self):
                if self.get_query_argument("response_type", "") != "code":
                    self.set_status(400)
                    self.finish("unsupported_response_type")
                    return
                if self.get_query_argument("code_challenge_method", "") != "S256":
                    self.set_status(400)
                    self.finish("invalid_request: S256 required")
                    return
                client_id = self.get_query_argument("client_id")
                redirect_uri = self.get_query_argument("redirect_uri")
                challenge = self.get_query_argument("code_challenge")
                state_param = self.get_query_argument("state")
                scope = self.get_query_argument("scope", "")
                code = server_ref.state.create_code(
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    code_challenge=challenge,
                    scope=scope,
                    principal=server_ref.principal,
                )
                params = urlencode({"code": code, "state": state_param, "iss": server_ref.origin})
                self.redirect(f"{redirect_uri}?{params}", status=302)

        class TokenHandler(RequestHandler):
            def post(self):
                grant_type = self.get_body_argument("grant_type", "")
                client_id = self.get_body_argument("client_id", "")
                if grant_type == "authorization_code":
                    status, payload = server_ref.state.exchange_code(
                        code=self.get_body_argument("code", ""),
                        client_id=client_id,
                        redirect_uri=self.get_body_argument("redirect_uri", ""),
                        code_verifier=self.get_body_argument("code_verifier", ""),
                    )
                elif grant_type == "refresh_token":
                    status, payload = server_ref.state.refresh(
                        refresh_token=self.get_body_argument("refresh_token", ""),
                        client_id=client_id,
                    )
                else:
                    status, payload = 400, {"error": "unsupported_grant_type"}
                self.set_status(status)
                self.set_header("Content-Type", "application/json")
                self.finish(json.dumps(payload))

        class RevokeHandler(RequestHandler):
            def post(self):
                tok = self.get_body_argument("token", "")
                if tok:
                    server_ref.state.revoke(token=tok)
                self.set_status(200)
                self.finish("")

        class WhoAmIHandler(RequestHandler):
            def get(self):
                auth = self.request.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    self.set_status(401)
                    self.finish(json.dumps({"error": "invalid_token"}))
                    return
                info = server_ref.state.validate_access_token(auth[7:].strip())
                if info is None:
                    self.set_status(401)
                    self.finish(json.dumps({"error": "invalid_token"}))
                    return
                self.set_header("Content-Type", "application/json")
                self.finish(
                    json.dumps(
                        {"principal": info["principal"], "display_name": info["display_name"]}
                    )
                )

        def run_loop():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            io_loop = IOLoop.current()
            app = Application(
                [
                    (r"/\.well-known/oauth-protected-resource/mcp", PRMHandler),
                    (r"/\.well-known/oauth-authorization-server", ASMHandler),
                    (r"/oauth/authorize", AuthorizeHandler),
                    (r"/oauth/token", TokenHandler),
                    (r"/oauth/revoke", RevokeHandler),
                    (r"/whoami", WhoAmIHandler),
                ]
            )
            http_server = HTTPServer(app)
            http_server.listen(self.port, address="127.0.0.1")
            self._loop = io_loop
            self._server = http_server
            self._started.set()
            io_loop.start()

        self._thread = threading.Thread(target=run_loop, daemon=True)
        self._thread.start()
        assert self._started.wait(timeout=5.0)
        return self

    def stop(self) -> None:
        if self._loop is not None:
            loop = self._loop
            server = self._server

            def _shutdown():
                if server is not None:
                    server.stop()
                loop.stop()

            loop.add_callback(_shutdown)
        if self._thread is not None:
            self._thread.join(timeout=5.0)


@pytest.fixture(autouse=True)
def _secret_env(monkeypatch, tmp_path):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setenv("FLOWDASH_SECRET_KEY_FILE", str(tmp_path / "keys" / "secret.key"))
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))


# ---------------------------------------------------------------------------
# 1. Config, YAML Schema & Kilo Pages Preset
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# 3. Discovery, PKCE S256, Callback Security & Encrypted Persistence
# ---------------------------------------------------------------------------


class TestOAuthDiscoveryPKCEAndCallback:
    async def test_full_pkce_flow_encrypts_tokens_and_checks_pkce(self, tmp_path):
        auth_state = FakeOAuthServerState(tmp_path / "auth.db", access_ttl=30.0)
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            store_path = tmp_path / "oauth.db"
            manager = OAuthTokenManager(SQLiteOAuthStore(store_path))
            cfg = kilo_pages_preset(
                name="pages",
                origin=fake_auth.origin,
                client_id_url="https://dash.example.com/oauth/client.json",
            )
            redirect_uri = "https://dash.example.com/oauth/callback"

            # Discover metadata
            meta = await manager.discover(cfg.url or "")
            assert meta.issuer == fake_auth.origin
            assert meta.token_endpoint == f"{fake_auth.origin}/oauth/token"
            assert "S256" in meta.code_challenge_methods_supported

            # Start authorization
            auth_url, cookie_nonce = await manager.start_authorization(
                cfg,
                user_id="alice",
                redirect_uri=redirect_uri,
                return_to="/data/integrations",
                signed_in=True,
                is_local=False,
            )
            q = parse_qs(urlsplit(auth_url).query)
            assert q["code_challenge_method"] == ["S256"]
            assert q["client_id"] == ["https://dash.example.com/oauth/client.json"]
            assert q["redirect_uri"] == [redirect_uri]

            # Wrong PKCE verifier directly against fake auth server is rejected.
            bad_code = auth_state.create_code(
                client_id="https://dash.example.com/oauth/client.json",
                redirect_uri=redirect_uri,
                code_challenge=pkce_s256_challenge("correct-verifier-1234567890" * 2),
                scope="pages:read",
            )
            status, body = auth_state.exchange_code(
                code=bad_code,
                client_id="https://dash.example.com/oauth/client.json",
                redirect_uri=redirect_uri,
                code_verifier="wrong-verifier-1234567890" * 2,
            )
            assert status == 400
            assert body["error"] == "invalid_grant"

            # Simulate user approving on fake auth server -> returns code + state + iss
            code = auth_state.create_code(
                client_id=q["client_id"][0],
                redirect_uri=redirect_uri,
                code_challenge=q["code_challenge"][0],
                scope=q["scope"][0],
                principal="alice@acme.example",
                display_name="Alice Analyst",
            )
            info, return_to = await manager.finish_authorization(
                state=q["state"][0],
                code=code,
                iss=fake_auth.origin,
                user_id="alice",
                cookie_nonce=cookie_nonce,
                signed_in=True,
                is_local=False,
            )
            assert return_to == "/data/integrations"
            assert info.status == "active"
            assert info.remote_principal == "alice@acme.example"
            assert info.remote_display_name == "Alice Analyst"
            assert info.days_until_expiry() is not None and 29.0 < info.days_until_expiry() <= 30.1

            # Verify access token decrypts and works, while plaintext is NEVER in oauth.db!
            lease = await manager.get_access_token("pages", "alice")
            assert lease.access_token.startswith("at_")
            raw_db = store_path.read_bytes()
            assert lease.access_token.encode() not in raw_db

            # Replaying the same state fails immediately.
            with pytest.raises(OAuthError, match="Unknown or already used"):
                await manager.finish_authorization(
                    state=q["state"][0],
                    code=code,
                    iss=fake_auth.origin,
                    user_id="alice",
                    cookie_nonce=cookie_nonce,
                    signed_in=True,
                    is_local=False,
                )
        finally:
            fake_auth.stop()

    async def test_callback_rejects_wrong_state_wrong_user_wrong_cookie_and_wrong_iss(
        self, tmp_path
    ):
        auth_state = FakeOAuthServerState(tmp_path / "auth.db")
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            manager = OAuthTokenManager(SQLiteOAuthStore(tmp_path / "oauth.db"))
            cfg = kilo_pages_preset(
                name="pages",
                origin=fake_auth.origin,
                client_id_url="https://dash.example.com/oauth/client.json",
            )
            redirect_uri = "https://dash.example.com/oauth/callback"

            async def _start():
                url, nonce = await manager.start_authorization(
                    cfg,
                    user_id="alice",
                    redirect_uri=redirect_uri,
                    signed_in=True,
                    is_local=False,
                )
                q = parse_qs(urlsplit(url).query)
                code = auth_state.create_code(
                    client_id=q["client_id"][0],
                    redirect_uri=redirect_uri,
                    code_challenge=q["code_challenge"][0],
                    scope=q["scope"][0],
                )
                return q["state"][0], code, nonce

            # Wrong state
            with pytest.raises(OAuthError, match="Unknown or already used"):
                await manager.finish_authorization(
                    state="bogus-state",
                    code="c1",
                    iss=fake_auth.origin,
                    user_id="alice",
                    cookie_nonce="n1",
                    signed_in=True,
                )

            # Wrong user (Bob tries to complete Alice's flow)
            st, code, nonce = await _start()
            with pytest.raises(OAuthError, match="does not match"):
                await manager.finish_authorization(
                    state=st,
                    code=code,
                    iss=fake_auth.origin,
                    user_id="bob",
                    cookie_nonce=nonce,
                    signed_in=True,
                )

            # Wrong cookie
            st, code, _nonce = await _start()
            with pytest.raises(OAuthError, match="binding cookie"):
                await manager.finish_authorization(
                    state=st,
                    code=code,
                    iss=fake_auth.origin,
                    user_id="alice",
                    cookie_nonce="wrong-cookie",
                    signed_in=True,
                )

            # Wrong iss (RFC 9207)
            st, code, nonce = await _start()
            with pytest.raises(OAuthError, match="issuer"):
                await manager.finish_authorization(
                    state=st,
                    code=code,
                    iss="https://evil-idp.example",
                    user_id="alice",
                    cookie_nonce=nonce,
                    signed_in=True,
                )

            # Storage blocked without sign-in on non-localhost
            with pytest.raises(OAuthStorageBlockedError):
                await manager.start_authorization(
                    cfg,
                    user_id="alice",
                    redirect_uri=redirect_uri,
                    signed_in=False,
                    is_local=False,
                )
        finally:
            fake_auth.stop()


# ---------------------------------------------------------------------------
# 4. Tornado Routes End-to-End (/oauth/client.json, /oauth/start, /oauth/callback, /oauth/disconnect)
# ---------------------------------------------------------------------------


class TestTornadoOAuthRoutes:
    async def test_cimd_start_callback_and_disconnect_over_http(self, tmp_path):
        auth_state = FakeOAuthServerState(tmp_path / "auth.db")
        fake_auth = LocalFakeOAuthServer(auth_state, principal="alice@acme.example").start()
        manager = OAuthTokenManager(SQLiteOAuthStore(tmp_path / "oauth.db"))
        cfg = kilo_pages_preset(
            name="pages",
            origin=fake_auth.origin,
            client_id_url="https://dash.acme.example/oauth/client.json",
        )
        active_user = {"user": "alice", "signed_in": True}

        async def resolve_user(_handler):
            return active_user["user"], active_user["signed_in"]

        ctx = OAuthRouteContext(
            get_manager=lambda: manager,
            get_servers=lambda: {"pages": cfg},
            get_auth_config=AuthConfig,
            get_public_base_url=lambda: "https://dash.acme.example",
            resolve_request_user=resolve_user,
        )
        app = Application(oauth_extra_patterns(ctx))
        port = LocalFakeOAuthServer._free_port()
        http_server = HTTPServer(app)
        http_server.listen(port, address="127.0.0.1")
        client = AsyncHTTPClient()
        try:
            # 1. CIMD metadata served at /oauth/client.json
            resp = await client.fetch(f"http://127.0.0.1:{port}/oauth/client.json")
            assert resp.code == 200
            cimd = json.loads(resp.body)
            assert cimd["client_id"] == "https://dash.acme.example/oauth/client.json"
            assert cimd["redirect_uris"] == ["https://dash.acme.example/oauth/callback"]
            assert cimd["token_endpoint_auth_method"] == "none"

            # 2. Start OAuth flow
            start_resp = await client.fetch(
                f"http://127.0.0.1:{port}/oauth/start?server=pages&next=/admin/mcp",
                follow_redirects=False,
                raise_error=False,
            )
            assert start_resp.code == 302
            auth_location = start_resp.headers["Location"]
            assert auth_location.startswith(f"{fake_auth.origin}/oauth/authorize?")
            set_cookie = start_resp.headers.get("Set-Cookie", "")
            assert OAUTH_STATE_COOKIE in set_cookie
            assert "HttpOnly" in set_cookie
            cookie_val = set_cookie.split(f"{OAUTH_STATE_COOKIE}=", 1)[1].split(";", 1)[0]

            # 3. Follow authorize redirect to fake auth server -> returns callback URL
            idp_resp = await client.fetch(auth_location, follow_redirects=False, raise_error=False)
            assert idp_resp.code == 302
            cb_query = urlsplit(idp_resp.headers["Location"]).query

            # 4. Wrong user hitting callback is rejected (400)
            active_user["user"] = "bob"
            bad_cb = await client.fetch(
                HTTPRequest(
                    f"http://127.0.0.1:{port}/oauth/callback?{cb_query}",
                    headers={"Cookie": f"{OAUTH_STATE_COOKIE}={cookie_val}"},
                    follow_redirects=False,
                ),
                raise_error=False,
            )
            assert bad_cb.code == 400
            assert manager.connection_info("pages", "alice") is None
            assert manager.connection_info("pages", "bob") is None

            # 5. Start again as Alice and complete callback cleanly
            active_user["user"] = "alice"
            start2 = await client.fetch(
                f"http://127.0.0.1:{port}/oauth/start?server=pages&next=/admin/mcp",
                follow_redirects=False,
                raise_error=False,
            )
            cookie2 = (
                start2.headers["Set-Cookie"].split(f"{OAUTH_STATE_COOKIE}=", 1)[1].split(";", 1)[0]
            )
            idp2 = await client.fetch(
                start2.headers["Location"], follow_redirects=False, raise_error=False
            )
            cb2_query = urlsplit(idp2.headers["Location"]).query
            cb2 = await client.fetch(
                HTTPRequest(
                    f"http://127.0.0.1:{port}/oauth/callback?{cb2_query}",
                    headers={"Cookie": f"{OAUTH_STATE_COOKIE}={cookie2}"},
                    follow_redirects=False,
                ),
                raise_error=False,
            )
            assert cb2.code == 302
            assert cb2.headers["Location"] == "/admin/mcp"
            conn = manager.connection_info("pages", "alice")
            assert conn is not None and conn.status == "active"

            # 6. Cross-origin POST /oauth/disconnect is refused
            xorig = await client.fetch(
                HTTPRequest(
                    f"http://127.0.0.1:{port}/oauth/disconnect",
                    method="POST",
                    body=urlencode({"server": "pages"}),
                    headers={"Origin": "https://evil.example"},
                ),
                raise_error=False,
            )
            assert xorig.code == 403
            assert manager.connection_info("pages", "alice") is not None

            # 7. Same-origin POST /oauth/disconnect revokes and removes connection
            disc = await client.fetch(
                HTTPRequest(
                    f"http://127.0.0.1:{port}/oauth/disconnect",
                    method="POST",
                    body=urlencode({"server": "pages"}),
                    headers={"Accept": "application/json"},
                ),
                raise_error=False,
            )
            assert disc.code == 200
            assert json.loads(disc.body)["disconnected"] is True
            assert manager.connection_info("pages", "alice") is None
            assert any(g["revoke_calls"] >= 1 for g in auth_state.all_grants())
        finally:
            http_server.stop()
            fake_auth.stop()

    async def test_route_refuses_non_localhost_without_sign_in(self, tmp_path):
        auth_state = FakeOAuthServerState(tmp_path / "auth.db")
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        manager = OAuthTokenManager(SQLiteOAuthStore(tmp_path / "oauth.db"))
        cfg = kilo_pages_preset(
            name="pages",
            origin=fake_auth.origin,
            client_id_url="https://dash.example.com/oauth/client.json",
        )

        async def no_user(_handler):
            return None, False

        ctx = OAuthRouteContext(
            get_manager=lambda: manager,
            get_servers=lambda: {"pages": cfg},
            resolve_request_user=no_user,
            # Untrusted forwarding header forces client_address() to return None -> non-local.
        )
        app = Application(oauth_extra_patterns(ctx))
        port = LocalFakeOAuthServer._free_port()
        http_server = HTTPServer(app)
        http_server.listen(port, address="127.0.0.1")
        client = AsyncHTTPClient()
        try:
            resp = await client.fetch(
                HTTPRequest(
                    f"http://127.0.0.1:{port}/oauth/start?server=pages",
                    headers={"X-Forwarded-For": "203.0.113.10"},
                    follow_redirects=False,
                ),
                raise_error=False,
            )
            assert resp.code == 403
            assert b"sign-in" in resp.body.lower()
        finally:
            http_server.stop()
            fake_auth.stop()


# ---------------------------------------------------------------------------
# 5. Single-Flight Refresh Across Threads AND 2+ OS Processes (Zero Replays!)
# ---------------------------------------------------------------------------


def _mp_refresh_worker(
    store_db: str,
    secret_key: str,
    rounds: int,
    gate_file: str,
    out_queue: multiprocessing.Queue,
) -> None:
    """Child OS process contending on expired tokens against the shared HTTP auth server."""
    import os

    os.environ[KEY_ENV] = secret_key
    manager = OAuthTokenManager(SQLiteOAuthStore(store_db), skew_seconds=0.02)

    async def run() -> list[tuple[int, str]]:
        while Path(gate_file).exists():
            await asyncio.sleep(0.005)
        seen: list[tuple[int, str]] = []
        for _ in range(rounds):
            lease = await manager.get_access_token("pages", "alice")
            seen.append((lease.generation, lease.access_token))
            await asyncio.sleep(0.03)
        return seen

    out_queue.put(asyncio.run(run()))


class TestSingleFlightRefresh:
    async def _seed_connection(
        self,
        manager: OAuthTokenManager,
        auth_state: FakeOAuthServerState,
        fake_auth: LocalFakeOAuthServer,
        *,
        user_id: str = "alice",
    ):
        cfg = kilo_pages_preset(
            name="pages",
            origin=fake_auth.origin,
            client_id_url="https://dash.example.com/oauth/client.json",
        )
        redirect_uri = "https://dash.example.com/oauth/callback"
        url, nonce = await manager.start_authorization(
            cfg, user_id=user_id, redirect_uri=redirect_uri, signed_in=True
        )
        q = parse_qs(urlsplit(url).query)
        code = auth_state.create_code(
            client_id=q["client_id"][0],
            redirect_uri=redirect_uri,
            code_challenge=q["code_challenge"][0],
            scope=q["scope"][0],
        )
        await manager.finish_authorization(
            state=q["state"][0],
            code=code,
            iss=fake_auth.origin,
            user_id=user_id,
            cookie_nonce=nonce,
            signed_in=True,
        )

    async def test_concurrent_refresh_from_threads_never_reuses_refresh_token(self, tmp_path):
        auth_state = FakeOAuthServerState(
            tmp_path / "auth.db", access_ttl=0.10, grace_window=0.05, refresh_delay=0.04
        )
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            store = SQLiteOAuthStore(tmp_path / "oauth.db")
            manager = OAuthTokenManager(store, skew_seconds=0.02)
            await self._seed_connection(manager, auth_state, fake_auth)
            await asyncio.sleep(0.12)  # Initial access token is now expired.

            barrier = threading.Barrier(6)
            results: list[tuple[int, str]] = []
            errors: list[BaseException] = []
            lock = threading.Lock()

            def thread_worker():
                try:
                    local_mgr = OAuthTokenManager(store, skew_seconds=0.02)
                    barrier.wait(timeout=5.0)
                    lease = asyncio.run(local_mgr.get_access_token("pages", "alice"))
                    with lock:
                        results.append((lease.generation, lease.access_token))
                except BaseException as exc:
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=thread_worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15.0)

            assert not errors
            assert len(results) == 6
            # All 6 threads got the exact same refreshed generation=2 token.
            assert {gen for gen, _ in results} == {2}
            assert len({tok for _, tok in results}) == 1
            grants = auth_state.all_grants()
            assert len(grants) == 1
            assert grants[0]["refresh_calls"] == 1
            assert grants[0]["replay_detected"] == 0
            assert grants[0]["revoked"] == 0
        finally:
            fake_auth.stop()

    async def test_concurrent_refresh_from_multiple_processes_never_reuses_refresh_token(
        self, tmp_path, monkeypatch
    ):
        key = fernet_key()
        monkeypatch.setenv(KEY_ENV, key)
        auth_state = FakeOAuthServerState(
            tmp_path / "auth.db", access_ttl=0.09, grace_window=0.02, refresh_delay=0.03
        )
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            store_db = tmp_path / "oauth.db"
            manager = OAuthTokenManager(SQLiteOAuthStore(store_db), skew_seconds=0.02)
            await self._seed_connection(manager, auth_state, fake_auth)
            await asyncio.sleep(0.11)  # Ensure initial token is expired.

            gate = tmp_path / "gate"
            gate.write_text("hold")
            ctx = multiprocessing.get_context("spawn")
            q: multiprocessing.Queue = ctx.Queue()
            procs = [
                ctx.Process(
                    target=_mp_refresh_worker,
                    args=(str(store_db), key, 4, str(gate), q),
                )
                for _ in range(3)
            ]
            for p in procs:
                p.start()
            await asyncio.sleep(0.15)
            gate.unlink()
            seen = [q.get(timeout=20.0) for _ in procs]
            for p in procs:
                p.join(timeout=10.0)
                assert p.exitcode == 0

            assert all(len(s) == 4 for s in seen)
            grants = auth_state.all_grants()
            assert len(grants) == 1
            assert grants[0]["revoked"] == 0
            assert grants[0]["replay_detected"] == 0
            # 3 processes * 4 rounds = 12 token lookups coalesced into only a few refreshes.
            assert 1 <= grants[0]["refresh_calls"] <= 5
        finally:
            fake_auth.stop()

    async def test_replay_after_grace_window_revokes_and_fails_fast_without_retry_storm(
        self, tmp_path
    ):
        auth_state = FakeOAuthServerState(
            tmp_path / "auth.db", access_ttl=0.05, grace_window=0.10, refresh_delay=0.01
        )
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            store = SQLiteOAuthStore(tmp_path / "oauth.db")
            manager = OAuthTokenManager(store, skew_seconds=0.02)
            await self._seed_connection(manager, auth_state, fake_auth)

            # Spend the stored refresh token externally and wait past the simulated 30s grace window.
            conn_rec = store.get_connection("pages:alice")
            assert conn_rec is not None and conn_rec.refresh_token_enc is not None
            from panel_flowdash.secret_store import resolve_secret

            spent_rt = resolve_secret(json.loads(conn_rec.refresh_token_enc))
            assert spent_rt is not None
            status, _ = auth_state.refresh(
                refresh_token=spent_rt, client_id="https://dash.example.com/oauth/client.json"
            )
            assert status == 200
            await asyncio.sleep(0.15)  # Exceeds 0.10s simulated 30s grace window.

            # Manager attempts refresh -> auth server detects replay & revokes grant.
            with pytest.raises(OAuthReauthRequired) as exc_info:
                await manager.get_access_token("pages", "alice")
            assert exc_info.value.reason == "revoked"

            grants = auth_state.all_grants()
            assert grants[0]["revoked"] == 1
            assert grants[0]["replay_detected"] == 1
            calls_after_revoke = grants[0]["refresh_calls"]

            # Tokens wiped locally and status is 'revoked'.
            after = store.get_connection("pages:alice")
            assert after is not None
            assert after.status == "revoked"
            assert after.access_token_enc is None
            assert after.refresh_token_enc is None

            # Subsequent call fails fast locally without calling /oauth/token again.
            with pytest.raises(OAuthReauthRequired):
                await manager.get_access_token("pages", "alice")
            assert auth_state.all_grants()[0]["refresh_calls"] == calls_after_revoke
        finally:
            fake_auth.stop()

    async def test_transient_503_preserves_refresh_token_and_recovers(self, tmp_path):
        auth_state = FakeOAuthServerState(
            tmp_path / "auth.db", access_ttl=0.05, grace_window=0.25, refresh_delay=0.01
        )
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            store = SQLiteOAuthStore(tmp_path / "oauth.db")
            manager = OAuthTokenManager(store, skew_seconds=0.02)
            await self._seed_connection(manager, auth_state, fake_auth)
            await asyncio.sleep(0.07)

            auth_state.set_transient_503(1)
            with pytest.raises(OAuthTransientError):
                await manager.get_access_token("pages", "alice")

            # Connection stays active and refresh token intact; next call succeeds!
            info = manager.connection_info("pages", "alice")
            assert info is not None and info.status == "active"
            lease = await manager.get_access_token("pages", "alice")
            assert lease.generation == 2
        finally:
            fake_auth.stop()

    async def test_401_force_after_generation_coalesces_single_refresh(self, tmp_path):
        auth_state = FakeOAuthServerState(
            tmp_path / "auth.db", access_ttl=60.0, grace_window=0.25, refresh_delay=0.03
        )
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        try:
            store = SQLiteOAuthStore(tmp_path / "oauth.db")
            manager = OAuthTokenManager(store, skew_seconds=5.0)
            await self._seed_connection(manager, auth_state, fake_auth)

            l1, l2 = await asyncio.gather(
                manager.get_access_token("pages", "alice", force_after_generation=1),
                manager.get_access_token("pages", "alice", force_after_generation=1),
            )
            assert l1.generation == 2 and l2.generation == 2
            assert l1.access_token == l2.access_token
            assert auth_state.all_grants()[0]["refresh_calls"] == 1
        finally:
            fake_auth.stop()

    async def test_sqlalchemy_oauth_store_single_flight_refresh(self, tmp_path):
        pytest.importorskip("sqlalchemy")
        from panel_flowdash.sql_store import SQLOAuthStore, database

        auth_state = FakeOAuthServerState(
            tmp_path / "auth.db", access_ttl=0.08, grace_window=0.05, refresh_delay=0.03
        )
        fake_auth = LocalFakeOAuthServer(auth_state).start()
        db = None
        try:
            db = database(f"sqlite:///{tmp_path / 'shared.db'}")
            store = SQLOAuthStore(db)
            manager = OAuthTokenManager(store, skew_seconds=0.02)
            await self._seed_connection(manager, auth_state, fake_auth)
            await asyncio.sleep(0.10)

            leases = await asyncio.gather(
                *[manager.get_access_token("pages", "alice") for _ in range(5)]
            )
            assert {lease.generation for lease in leases} == {2}
            assert len({lease.access_token for lease in leases}) == 1
            assert auth_state.all_grants()[0]["refresh_calls"] == 1
            assert auth_state.all_grants()[0]["replay_detected"] == 0
        finally:
            if db is not None:
                db.engine.dispose()
            fake_auth.stop()

    def test_server_status_reports_connected_expiry_7day_warning_and_revoked(self, tmp_path):
        from panel_flowdash.oauth import OAuthConnectionInfo

        cfg = kilo_pages_preset(origin="https://pages.acme.example")
        now = dt.datetime.now(dt.UTC)

        # Not connected
        st = server_status(cfg, oauth_info=None)
        assert st.chip == "Not connected"

        # Active (> 7 days)
        info_ok = OAuthConnectionInfo(
            server_id="pages",
            user_id="alice",
            status="active",
            scopes=KILO_PAGES_DEFAULT_SCOPES,
            remote_principal="alice@acme.example",
            remote_display_name="Alice",
            authorized_at=now - dt.timedelta(days=5),
            grant_expires_at=now + dt.timedelta(days=25),
            access_expires_at=now + dt.timedelta(minutes=10),
            generation=1,
        )
        st_ok = server_status(cfg, oauth_info=info_ok)
        assert st_ok.chip == "Connected"
        assert "Alice (alice@acme.example)" in st_ok.detail
        assert "expires in 25 days" in st_ok.detail

        # Expiring soon (<= 7 days warning)
        info_warn = OAuthConnectionInfo(
            server_id="pages",
            user_id="alice",
            status="active",
            scopes=KILO_PAGES_DEFAULT_SCOPES,
            remote_principal="alice@acme.example",
            remote_display_name="Alice",
            authorized_at=now - dt.timedelta(days=25),
            grant_expires_at=now + dt.timedelta(days=5),
            access_expires_at=now + dt.timedelta(minutes=10),
            generation=1,
        )
        st_warn = server_status(cfg, oauth_info=info_warn)
        assert st_warn.chip == "Expiring soon"
        assert st_warn.tone == "warning"
        assert "expires in 5 days" in st_warn.detail

        # Revoked
        info_rev = OAuthConnectionInfo(
            server_id="pages",
            user_id="alice",
            status="revoked",
            scopes=KILO_PAGES_DEFAULT_SCOPES,
            remote_principal="alice@acme.example",
            remote_display_name="Alice",
            authorized_at=now - dt.timedelta(days=5),
            grant_expires_at=now + dt.timedelta(days=25),
            access_expires_at=None,
            generation=2,
        )
        st_rev = server_status(cfg, oauth_info=info_rev)
        assert st_rev.chip == "Revoked"
        assert st_rev.error is True

        # Storage blocked
        st_blk = server_status(cfg, oauth_blocked="Sign in required")
        assert st_blk.chip == "Needs setup"
        assert "Sign in required" in st_blk.detail

    def test_build_client_metadata_format(self):
        doc = build_client_metadata(
            "https://dash.acme.example", client_name="Acme FlowDash", prefix="/app"
        )
        assert doc == {
            "client_id": "https://dash.acme.example/app/oauth/client.json",
            "client_name": "Acme FlowDash",
            "redirect_uris": ["https://dash.acme.example/app/oauth/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
