"""The MCP SDK's OAuth client and panel-agents' token provider, applied to FlowDash's stored connections.

It needs the ``mcp`` extra; :mod:`panel_flowdash.oauth` imports it only where it is used.
"""

from __future__ import annotations

import asyncio
import datetime as dt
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
from panel_agents.oauth import ReauthorizationRequired, StoredOAuthProvider

from panel_flowdash.mcp import origin_base_url, url_origin
from panel_flowdash.netguard import EndpointBlocked, async_client, url_problem
from panel_flowdash.oauth import (
    OAuthError,
    OAuthReauthRequired,
    OAuthTokenManager,
    _is_loopback_host,
    _time,
    allowed_endpoint,
    decrypt_json,
    encrypt_json,
    single_flight,
)

#: Discovery and code exchange requests give up after this long.
HTTP_TIMEOUT_SECONDS = 15.0

#: Metadata and token responses are small JSON documents.
MAX_RESPONSE_BYTES = 1_000_000


def _client(timeout: float = HTTP_TIMEOUT_SECONDS) -> httpx2.AsyncClient:
    return async_client(timeout=timeout, max_bytes=MAX_RESPONSE_BYTES)


def expiry(tokens: OAuthToken) -> str | None:
    """When *tokens*' access token expires, as stored, or None when the server didn't say."""
    if tokens.expires_in is None:
        return None
    return (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=tokens.expires_in)).isoformat()


async def discover(server_url: str) -> tuple[ProtectedResourceMetadata | None, OAuthMetadata]:
    """Find the authorization server of the MCP server at *server_url* (RFC 9728, then RFC 8414).

    Every endpoint has to use https, or http on loopback when the MCP server
    itself is on loopback, and every request goes only to the public addresses
    (or the ones the operator allowed) that :mod:`panel_flowdash.netguard`
    checks, so a remote server can't point FlowDash's requests at the host
    FlowDash runs on or its network.
    """
    origin = url_origin(server_url)
    loopback = origin is not None and _is_loopback_host(origin[1])

    def check(url: t.Any, what: str) -> None:
        if url is not None and not allowed_endpoint(str(url), allow_loopback=loopback):
            where = " (or loopback http://)." if loopback else " on a non-loopback host."
            raise OAuthError(f"The {what} {str(url)!r} must use https://{where}")

    check(server_url, "MCP server URL")
    try:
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
            for url in build_oauth_authorization_server_metadata_discovery_urls(
                issuer, server_url
            ):
                response = await client.send(create_oauth_metadata_request(url))
                ok, metadata = await handle_auth_metadata_response(response)
                if metadata is not None or not ok:
                    break
    except EndpointBlocked as exc:
        raise OAuthError(str(exc)) from None
    if metadata is None:
        raise OAuthError(
            f"Could not discover OAuth authorization server metadata for {server_url}."
        )
    expected = issuer or origin_base_url(server_url) or ""
    if not issuers_match(str(metadata.issuer), expected):
        raise OAuthError(f"Authorization server issuer {metadata.issuer} is not {expected}.")
    check(metadata.authorization_endpoint, "authorization endpoint")
    check(metadata.token_endpoint, "token endpoint")
    if problem := url_problem(str(metadata.token_endpoint)):
        raise OAuthError(problem)
    methods = metadata.code_challenge_methods_supported
    if not methods or "S256" not in methods:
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
    except (OAuthFlowError, EndpointBlocked) as exc:
        raise OAuthError(str(exc)) from exc
    assert context.current_tokens is not None and context.client_info is not None
    return context.current_tokens, context.client_info.model_dump(mode="json", exclude_none=True)


class StoredConnection:
    """panel-agents' ``GrantStorage`` for one user's stored connection to one server."""

    def __init__(self, manager: OAuthTokenManager, server: str, user: str):
        self._manager, self._store = manager, manager.store
        self._server, self._user = server, user

    def _secret(self) -> dict[str, t.Any]:
        data = self._store.get("conn", self._server, self._user) or {}
        try:
            return decrypt_json(data["secret"]) if data.get("secret") else {}
        except OAuthReauthRequired as exc:
            raise ReauthorizationRequired(str(exc), reason="revoked") from exc

    async def get_tokens(self) -> OAuthToken | None:
        tokens = (await asyncio.to_thread(self._secret)).get("tokens")
        return OAuthToken.model_validate(tokens) if tokens else None

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        info = (await asyncio.to_thread(self._secret)).get("client_info")
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def get_token_expiry(self) -> float | None:
        data = await asyncio.to_thread(self._store.get, "conn", self._server, self._user)
        expires = _time((data or {}).get("expires_at"))
        return expires.timestamp() if expires else None

    async def _change(self, key: str, value: dict[str, t.Any], **fields: t.Any) -> None:
        def change(data: dict[str, t.Any] | None) -> dict[str, t.Any]:
            if data is None:
                raise ReauthorizationRequired(
                    f"{self._server} was disconnected; connect it again."
                )
            secret = decrypt_json(data["secret"]) if data.get("secret") else {}
            secret[key] = value
            signed_in = data.get("signed_in", False)
            data.update(fields, secret=encrypt_json(secret, signed_in=signed_in))
            return data

        await asyncio.to_thread(self._store.update, "conn", self._server, self._user, change)

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self._change("tokens", tokens.model_dump(mode="json"), expires_at=expiry(tokens))

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._change("client_info", client_info.model_dump(mode="json", exclude_none=True))

    async def discard_tokens(self, reason: str) -> None:
        await asyncio.to_thread(self._manager.set_status, self._server, self._user, reason)

    def refresh_lock(self) -> t.AsyncContextManager[None]:
        return single_flight(self._store, self._server, self._user)


def provider(
    manager: OAuthTokenManager, server: str, user: str, server_url: str, data: t.Mapping
) -> StoredOAuthProvider:
    """Return the ``httpx2.Auth`` for *user*'s connection *data* to *server*."""
    prm = data.get("prm")
    return StoredOAuthProvider(
        server_url,
        StoredConnection(manager, server, user),
        oauth_metadata=OAuthMetadata.model_validate(data["metadata"]),
        protected_resource_metadata=ProtectedResourceMetadata.model_validate(prm) if prm else None,
    )


__all__ = [
    "PKCEParameters",
    "StoredConnection",
    "authorization_url",
    "discover",
    "exchange_code",
    "expiry",
    "provider",
]
