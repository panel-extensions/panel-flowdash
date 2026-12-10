"""The MCP SDK's OAuth client, applied to FlowDash's stored OAuth connections.

It needs the ``mcp`` extra; :mod:`panel_flowdash.oauth` imports it only where it is used.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import typing as t
from urllib.parse import urlencode

import httpx2
from mcp.client.auth import OAuthClientProvider, OAuthFlowError, PKCEParameters
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    create_client_info_from_metadata_url,
    create_oauth_metadata_request,
    handle_auth_metadata_response,
    handle_protected_resource_response,
    issuers_match,
    validate_authorization_response_iss,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url

from panel_flowdash.mcp import origin_base_url, url_origin
from panel_flowdash.oauth import (
    REFRESH_SKEW_SECONDS,
    REFRESH_TIMEOUT_SECONDS,
    OAuthError,
    OAuthReauthRequired,
    OAuthTokenManager,
    OAuthTransientError,
    _is_loopback_host,
    _time,
    allowed_endpoint,
    decrypt_json,
    encrypt_json,
    single_flight,
)

logger = logging.getLogger(__name__)


def _client(timeout: float = REFRESH_TIMEOUT_SECONDS) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=timeout, follow_redirects=False)


def expiry(tokens: OAuthToken) -> str | None:
    """When *tokens*' access token expires, as stored, or None when the server didn't say."""
    if tokens.expires_in is None:
        return None
    return (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=tokens.expires_in)).isoformat()


async def discover(server_url: str) -> tuple[ProtectedResourceMetadata | None, OAuthMetadata]:
    """Find the authorization server of the MCP server at *server_url* (RFC 9728, then RFC 8414).

    Every endpoint has to use https, or http on loopback when the MCP server
    itself is on loopback, so a remote server can't point FlowDash's requests
    at the host FlowDash runs on.
    """
    origin = url_origin(server_url)
    loopback = origin is not None and _is_loopback_host(origin[1])

    def check(url: t.Any, what: str) -> None:
        if url is not None and not allowed_endpoint(str(url), allow_loopback=loopback):
            where = " (or loopback http://)." if loopback else " on a non-loopback host."
            raise OAuthError(f"The {what} {str(url)!r} must use https://{where}")

    check(server_url, "MCP server URL")
    async with _client() as client:
        prm = None
        for url in build_protected_resource_metadata_discovery_urls(None, server_url):
            response = await client.send(create_oauth_metadata_request(url))
            if prm := await handle_protected_resource_response(response):
                break
        if prm is not None and not check_resource_allowed(
            resource_url_from_server_url(server_url), str(prm.resource)
        ):
            raise OAuthError(
                f"Protected-resource metadata names {str(prm.resource)!r}, not {server_url!r}."
            )
        issuer = str(prm.authorization_servers[0]) if prm else None
        check(issuer, "authorization server")
        metadata = None
        for url in build_oauth_authorization_server_metadata_discovery_urls(issuer, server_url):
            response = await client.send(create_oauth_metadata_request(url))
            ok, metadata = await handle_auth_metadata_response(response)
            if metadata is not None or not ok:
                break
    if metadata is None:
        raise OAuthError(
            f"Could not discover OAuth authorization server metadata for {server_url}."
        )
    expected = issuer or origin_base_url(server_url) or ""
    if not issuers_match(str(metadata.issuer), expected):
        raise OAuthError(f"Authorization server issuer {metadata.issuer} is not {expected}.")
    check(metadata.authorization_endpoint, "authorization endpoint")
    check(metadata.token_endpoint, "token endpoint")
    check(metadata.revocation_endpoint, "revocation endpoint")
    methods = metadata.code_challenge_methods_supported
    if methods and "S256" not in methods:
        raise OAuthError("The authorization server does not support PKCE S256.")
    return prm, metadata


class _Captured:
    """A ``TokenStorage`` holding what the SDK gives it, for a caller that stores it itself."""

    tokens: OAuthToken | None = None
    client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


def _provider(pending: t.Mapping[str, t.Any], client_id: str) -> OAuthClientProvider:
    """Return the SDK's provider for *pending*, as it stands after discovery and registration."""
    redirect_uri = pending["redirect_uri"]
    provider = OAuthClientProvider(
        pending["resource"],
        OAuthClientMetadata(
            redirect_uris=[redirect_uri], scope=" ".join(pending["scopes"]) or None
        ),
        _Captured(),
    )
    context = provider.context
    context.oauth_metadata = OAuthMetadata.model_validate(pending["metadata"])
    if pending.get("prm"):
        context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(
            pending["prm"]
        )
    context.client_info = create_client_info_from_metadata_url(
        client_id, redirect_uris=[redirect_uri]
    )
    return provider


def authorization_url(pending: t.Mapping[str, t.Any], state: str, pkce: PKCEParameters) -> str:
    """Return the authorization request the SDK's flow would send the browser to for *pending*."""
    context = _provider(pending, pending["client_id"]).context
    params = {
        "response_type": "code",
        "client_id": pending["client_id"],
        "redirect_uri": pending["redirect_uri"],
        "state": state,
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
    }
    if context.should_include_resource_param():
        params["resource"] = context.get_resource_url()
    if context.client_metadata.scope:
        params["scope"] = context.client_metadata.scope
    endpoint = str(context.oauth_metadata.authorization_endpoint)
    return f"{endpoint}{'&' if '?' in endpoint else '?'}{urlencode(params)}"


async def exchange_code(
    pending: t.Mapping[str, t.Any], code: str, verifier: str, iss: str | None
) -> tuple[OAuthToken, dict[str, t.Any]]:
    """Exchange the authorization *code* the callback got for *pending*'s tokens.

    Returns the tokens and the client information to refresh them with.
    """
    provider = _provider(pending, pending["client_id"])
    context = provider.context
    try:
        validate_authorization_response_iss(iss, context.oauth_metadata)
        request = await provider._exchange_token_authorization_code(code, verifier)
        async with _client() as client:
            await provider._handle_token_response(await client.send(request))
    except OAuthFlowError as exc:
        raise OAuthError(str(exc)) from exc
    assert context.current_tokens is not None and context.client_info is not None
    return context.current_tokens, context.client_info.model_dump(mode="json", exclude_none=True)


async def whoami(url: str, access_token: str) -> tuple[str | None, str | None]:
    """Return the ``(principal, display name)`` *url* reports for *access_token*, best effort."""
    try:
        async with _client(5.0) as client:
            response = await client.get(url, headers={"Authorization": f"Bearer {access_token}"})
        payload = response.json() if response.status_code == 200 else {}
    except Exception as exc:
        logger.debug("OAuth whoami lookup at %s failed: %s", url, exc)
        return None, None
    account = payload.get("account", payload) if isinstance(payload, dict) else {}
    if not isinstance(account, dict):
        return None, None

    def first(*keys: str) -> str | None:
        values = (account.get(key) for key in keys)
        return next((v.strip() for v in values if isinstance(v, str) and v.strip()), None)

    principal = first("principal", "email", "username", "sub", "user", "login", "id")
    return principal, first("display_name", "displayName", "name")


async def revoke(endpoint: str, secret: t.Mapping[str, t.Any]) -> None:
    """Revoke the refresh token in *secret* (or its access token) at *endpoint* (RFC 7009)."""
    tokens = secret.get("tokens") or {}
    token = tokens.get("refresh_token") or tokens.get("access_token")
    if token:
        data = {"token": token, "client_id": (secret.get("client_info") or {}).get("client_id")}
        async with _client(5.0) as client:
            await client.post(endpoint, data={k: v for k, v in data.items() if v})


class StoredTokens:
    """The SDK's ``TokenStorage`` for one stored connection; new tokens count a new generation."""

    def __init__(self, manager: OAuthTokenManager, server: str, user: str):
        self._store, self._server, self._user = manager.store, server, user

    def _secret(self) -> dict[str, t.Any]:
        data = self._store.get("conn", self._server, self._user) or {}
        return decrypt_json(data["secret"]) if data.get("secret") else {}

    async def get_tokens(self) -> OAuthToken | None:
        tokens = (await asyncio.to_thread(self._secret)).get("tokens")
        return OAuthToken.model_validate(tokens) if tokens else None

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        info = (await asyncio.to_thread(self._secret)).get("client_info")
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def _change(self, key: str, value: dict[str, t.Any], **fields: t.Any) -> None:
        def change(data: dict[str, t.Any] | None) -> dict[str, t.Any]:
            if data is None:
                raise OAuthReauthRequired(f"{self._server} was disconnected; connect it again.")
            secret = decrypt_json(data["secret"]) if data.get("secret") else {}
            secret[key] = value
            data.update(
                fields, secret=encrypt_json(secret, signed_in=data.get("signed_in", False))
            )
            if key == "tokens":
                data["generation"] = data.get("generation", 0) + 1
            return data

        await asyncio.to_thread(self._store.update, "conn", self._server, self._user, change)

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self._change("tokens", tokens.model_dump(mode="json"), expires_at=expiry(tokens))

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._change("client_info", client_info.model_dump(mode="json", exclude_none=True))


class FlowDashOAuthProvider(OAuthClientProvider):
    """The SDK's provider for one stored connection: it refreshes once across processes and never authorizes.

    The SDK refreshes inside its auth flow with no hook to hold a lock around
    the refresh, loads stored tokens without their expiry and answers a 401
    with a new authorization. This flow keeps the SDK's refresh request and
    response handling, but loads the connection itself, refreshes holding
    :func:`~panel_flowdash.oauth.single_flight` after reading the connection
    again, so a refresh token another process spent is never sent twice, and
    raises :class:`~panel_flowdash.oauth.OAuthReauthRequired` where the SDK
    would start an authorization.
    """

    # The flow reads only status codes, so a streamed MCP response is never read in full here.
    requires_response_body = False

    def __init__(self, manager: OAuthTokenManager, server: str, user: str, server_url: str):
        super().__init__(
            server_url,
            OAuthClientMetadata(redirect_uris=None),
            StoredTokens(manager, server, user),
        )
        self._manager, self._server, self._user = manager, server, user
        self._generation: int | None = None

    async def _load(self) -> None:
        data = await asyncio.to_thread(
            self._manager.usable_record, self._server, self._user, self.context.server_url
        )
        secret = decrypt_json(data["secret"]) if data.get("secret") else {}
        context = self.context
        tokens, info = secret.get("tokens"), secret.get("client_info")
        context.current_tokens = OAuthToken.model_validate(tokens) if tokens else None
        context.client_info = OAuthClientInformationFull.model_validate(info) if info else None
        context.oauth_metadata = OAuthMetadata.model_validate(data["metadata"])
        if data.get("prm"):
            context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(
                data["prm"]
            )
        expires = _time(data.get("expires_at"))
        context.token_expiry_time = expires.timestamp() - REFRESH_SKEW_SECONDS if expires else None
        self._generation = data.get("generation", 1)

    async def _refreshed(self, response: httpx2.Response) -> None:
        if response.status_code in (400, 401):
            await asyncio.to_thread(self._manager.set_status, self._server, self._user, "revoked")
            raise OAuthReauthRequired(
                f"{self._server} authorization was revoked or expired; reconnect to use its tools.",
                reason="revoked",
            )
        if not await self._handle_refresh_response(response):
            raise OAuthTransientError(
                f"Refreshing the {self._server} token failed with HTTP {response.status_code}."
            )
        self._generation = (self._generation or 0) + 1

    async def _auth_flow(
        self, request: httpx2.Request
    ) -> t.AsyncGenerator[httpx2.Request, httpx2.Response]:
        if url_origin(str(request.url)) != url_origin(self.context.server_url):
            raise OAuthReauthRequired(f"{self._server} request left its configured origin.")
        if self._generation is None:
            await self._load()
        rejected = False
        while True:
            if rejected or not self.context.is_token_valid():
                seen = self._generation
                async with single_flight(self._manager.store, self._server, self._user):
                    await self._load()
                    if self._generation == seen:
                        if not self.context.can_refresh_token():
                            await asyncio.to_thread(
                                self._manager.set_status, self._server, self._user, "expired"
                            )
                            raise OAuthReauthRequired(
                                f"{self._server} authorization expired; reconnect to use its tools.",
                                reason="expired",
                            )
                        refresh = await self._refresh_token()
                        refresh.extensions["timeout"] = httpx2.Timeout(
                            REFRESH_TIMEOUT_SECONDS
                        ).as_dict()
                        await self._refreshed((yield refresh))
            self._add_auth_header(request)
            response = yield request
            if response.status_code != 401 or rejected:
                return
            rejected = True


__all__ = [
    "FlowDashOAuthProvider",
    "PKCEParameters",
    "StoredTokens",
    "authorization_url",
    "discover",
    "exchange_code",
    "expiry",
    "revoke",
    "whoami",
]
