from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from tornado.ioloop import IOLoop
from tornado.web import Application, RequestHandler

from panel_flowdash.oauth import decrypt_json
from panel_flowdash.secret_store import KEY_ENV, fernet_key

CLIENT_ID = "https://dash.example.com/oauth/client.json"


REDIRECT_URI = "https://dash.example.com/oauth/callback"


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


def stored_tokens(manager, user: str = "alice") -> dict:
    return decrypt_json(manager.store.get("conn", "pages", user)["secret"])["tokens"]
