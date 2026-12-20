"""Keep FlowDash's outbound connections off its own host, private networks and cloud metadata.

Project settings name the servers FlowDash connects to (MCP servers and
their OAuth endpoints, webhooks, SMTP servers, AI provider URLs), and
whoever edits a project is not necessarily trusted with the network the
server runs in. Every connection made for such a setting goes through
:func:`resolve`, which looks the name up once, refuses it if any address
is not a public one, and hands back the checked addresses so the socket
connects to exactly those (a name can't resolve to a public address for
the check and a private one for the connection).

Operators allow intranet servers (a local Ollama, an internal MCP server
or SMTP relay) with ``FLOWDASH_ALLOW_PRIVATE_ENDPOINTS``: a comma or space
separated list of networks (``10.0.0.0/8``, ``127.0.0.1``), host names
(``ollama.internal``, or ``.corp.example`` for its subdomains) or ``*``
for every private address. Link-local and cloud metadata addresses are
refused even then.
"""

from __future__ import annotations

import functools
import http.client
import ipaddress
import os
import socket
import ssl
import typing as t
from urllib.parse import urlsplit

ALLOW_ENV = "FLOWDASH_ALLOW_PRIVATE_ENDPOINTS"

#: Metadata services outside the link-local range (Azure's wire server, Alibaba's, AWS's IPv6).
_METADATA = frozenset(
    ipaddress.ip_address(a) for a in ("168.63.129.16", "100.100.100.200", "fd00:ec2::254")
)

#: IPv6 prefixes whose last 32 bits are an IPv4 address (NAT64, IPv4-translated, IPv4-compatible).
_EMBEDDED_IPV4 = tuple(
    ipaddress.ip_network(n) for n in ("64:ff9b::/96", "::ffff:0:0:0/96", "::/96")
)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class EndpointBlocked(ValueError):
    """A connection to a host or private address the operator did not allow."""


def _address(value: str) -> Address:
    ip = ipaddress.ip_address(value)
    if ip.version == 6 and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip


def _never(ip: Address) -> bool:
    if ip.version == 6 and any(ip in n for n in _EMBEDDED_IPV4):
        if _never(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)):
            return True
    return (
        ip in _METADATA
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or (ip.version == 6 and bool(ip.sixtofour or ip.teredo))
    )


def _private(ip: Address) -> bool:
    return not ip.is_global or ip.is_loopback or ip.is_reserved


def allowlist() -> tuple[
    bool, tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...], tuple[str, ...]
]:
    """Return what the operator allowed: everything private, these networks, these hosts."""
    networks, hosts, every = [], [], False
    for entry in os.environ.get(ALLOW_ENV, "").replace(",", " ").split():
        if entry == "*":
            every = True
            continue
        try:
            networks.append(ipaddress.ip_network(entry.strip("[]"), strict=False))
        except ValueError:
            hosts.append(entry.lower().rstrip("."))
    return every, tuple(networks), tuple(hosts)


def _host_allowed(host: str, hosts: t.Iterable[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == h or (h.startswith(".") and host.endswith(h)) for h in hosts)


def check(host: str, ip: str | Address) -> None:
    """Raise :class:`EndpointBlocked` unless *host*, at address *ip*, may be connected to."""
    address = _address(str(ip))
    if _never(address):
        raise EndpointBlocked(f"{host} is a link-local or metadata address.")
    if not _private(address):
        return
    every, networks, hosts = allowlist()
    if every or _host_allowed(host, hosts) or any(address in n for n in networks):
        return
    raise EndpointBlocked(
        f"{host} is on this server or a private network; the operator can allow it in {ALLOW_ENV}."
    )


def resolve(host: str, port: int) -> list[tuple[int, str]]:
    """Look *host* up once and return its ``(family, address)`` pairs, if all may be used."""
    host = host.strip("[]")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise OSError(f"{host} could not be resolved.") from exc
    found: list[tuple[int, str]] = []
    for family, *_, sockaddr in infos:
        ip = str(sockaddr[0]).partition("%")[0]
        check(host, ip)
        if (family, ip) not in found:
            found.append((family, ip))
    if not found:
        raise OSError(f"{host} could not be resolved.")
    return found


def url_problem(url: t.Any) -> str | None:
    """Return why FlowDash would refuse to connect to *url*'s host, without resolving it.

    Only a literal address (or ``localhost``) can be refused here; the
    address a name resolves to is checked when connecting.
    """
    try:
        host = urlsplit(url).hostname if isinstance(url, str) else None
    except ValueError:
        return None
    return host_problem(host or "")


def host_problem(host: str) -> str | None:
    """Return why FlowDash would refuse to connect to *host* if it is a literal address."""
    host = host.strip().strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        ip = "127.0.0.1"
    else:
        try:
            ip = str(ipaddress.ip_address(host))
        except ValueError:
            return None
    try:
        check(host, ip)
    except EndpointBlocked as exc:
        return str(exc)
    return None


def create_connection(
    address: tuple[str, int],
    timeout: float | None = None,
    source_address: tuple[str, int] | None = None,
    **_: t.Any,
) -> socket.socket:
    """``socket.create_connection`` that connects only to addresses :func:`resolve` allows."""
    host, port = address
    error: OSError | None = None
    for _family, ip in resolve(host, port):
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as exc:
            error = exc
    assert error is not None
    raise error


def http_connection(url: str, timeout: float) -> t.Any:
    """Return an ``http.client`` connection to *url*'s server that only reaches allowed addresses."""
    parts = urlsplit(url)
    if parts.scheme == "https":
        connection: t.Any = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context()
        )
    else:
        connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    connection._create_connection = create_connection
    return connection


class GuardedSMTPMixin:
    """Connect ``smtplib.SMTP`` (and ``SMTP_SSL``) only to allowed addresses.

    TLS still verifies the configured host name: smtplib passes ``self._host``.
    """

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        error: OSError | None = None
        for _family, ip in resolve(host, port):
            try:
                return super()._get_socket(ip, port, timeout)  # type: ignore[misc]
            except OSError as exc:
                error = exc
        assert error is not None
        raise error


def tornado_resolver() -> t.Any:
    """Return a Tornado ``Resolver`` that answers only with allowed addresses."""
    from tornado.ioloop import IOLoop
    from tornado.netutil import Resolver

    class GuardedResolver(Resolver):
        async def resolve(self, host, port, family=socket.AF_UNSPEC):
            pairs = await IOLoop.current().run_in_executor(None, resolve, host, port)
            return [
                (f, (ip, port) if f == socket.AF_INET else (ip, port, 0, 0))
                for f, ip in pairs
                if family in (socket.AF_UNSPEC, f)
            ]

    return GuardedResolver()


def _default_limits() -> t.Any:
    import httpx2

    # httpx2.AsyncClient's own defaults; a bare httpcore2 pool would never expire idle sockets.
    return httpx2.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0)


@functools.cache
def _httpx2_types() -> tuple[type, type]:
    import anyio
    import httpcore2
    import httpx2

    class GuardedBackend(httpcore2.AsyncNetworkBackend):
        def __init__(self) -> None:
            self._inner = httpcore2.AnyIOBackend()

        async def connect_tcp(
            self, host, port, timeout=None, local_address=None, socket_options=None
        ):
            try:
                pairs = await anyio.to_thread.run_sync(resolve, host, port)
            except EndpointBlocked:
                raise
            except OSError as exc:
                raise httpcore2.ConnectError(str(exc)) from exc
            error: Exception | None = None
            for _family, ip in pairs:
                try:
                    return await self._inner.connect_tcp(
                        ip, port, timeout, local_address, socket_options
                    )
                except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as exc:
                    error = exc
            assert error is not None
            raise error

        async def connect_unix_socket(self, *args, **kwargs):
            raise httpcore2.ConnectError("Unix sockets are not allowed.")

        async def sleep(self, seconds: float) -> None:
            await self._inner.sleep(seconds)

    class LimitedStream(httpx2.AsyncByteStream):
        def __init__(self, stream: t.Any, limit: int) -> None:
            self._stream, self._limit = stream, limit

        async def __aiter__(self):
            seen = 0
            async for chunk in self._stream:
                seen += len(chunk)
                if seen > self._limit:
                    await self._stream.aclose()
                    raise httpx2.DecodingError("The response is larger than FlowDash accepts.")
                yield chunk

        async def aclose(self) -> None:
            await self._stream.aclose()

    class GuardedTransport(httpx2.AsyncHTTPTransport):
        """httpx2's transport, connecting only to allowed addresses and capping response bodies."""

        def __init__(
            self,
            *,
            verify: t.Any = True,
            max_bytes: int | None = None,
            limits: t.Any = None,
        ) -> None:
            limits = limits or _default_limits()
            # Built without proxies: a proxy would make the connection, not FlowDash.
            self._pool = httpcore2.AsyncConnectionPool(
                ssl_context=httpx2.create_ssl_context(verify=verify),
                max_connections=limits.max_connections,
                max_keepalive_connections=limits.max_keepalive_connections,
                keepalive_expiry=limits.keepalive_expiry,
                network_backend=GuardedBackend(),
            )
            self._max_bytes = max_bytes

        async def handle_async_request(self, request):
            if request.url.scheme not in ("http", "https"):
                raise httpx2.UnsupportedProtocol("Only http(s) URLs are allowed.")
            if self._max_bytes is not None:
                # The cap counts wire bytes, so a compressed body could still expand past it.
                request.headers["accept-encoding"] = "identity"
            response = await super().handle_async_request(request)
            if self._max_bytes is None:
                return response
            if response.headers.get("content-encoding", "").strip().lower() not in (
                "",
                "identity",
            ):
                await response.aclose()
                raise httpx2.DecodingError("FlowDash accepts only uncompressed responses here.")
            length = response.headers.get("content-length", "")
            if length.isdigit() and int(length) > self._max_bytes:
                await response.aclose()
                raise httpx2.DecodingError("The response is larger than FlowDash accepts.")
            return httpx2.Response(
                status_code=response.status_code,
                headers=response.headers,
                stream=LimitedStream(response.stream, self._max_bytes),
                extensions=response.extensions,
            )

    return GuardedTransport, LimitedStream


def async_transport(
    *, max_bytes: int | None = None, verify: t.Any = True, limits: t.Any = None
) -> t.Any:
    """Return an ``httpx2.AsyncBaseTransport`` that connects only to allowed addresses."""
    transport, _ = _httpx2_types()
    return transport(verify=verify, max_bytes=max_bytes, limits=limits)


def async_client(*, max_bytes: int | None = None, **kwargs: t.Any) -> t.Any:
    """Return an ``httpx2.AsyncClient`` that ignores proxy settings and reaches only allowed hosts."""
    import httpx2

    verify = kwargs.pop("verify", True)
    limits = kwargs.pop("limits", None)
    kwargs.setdefault("follow_redirects", False)
    return httpx2.AsyncClient(
        transport=async_transport(max_bytes=max_bytes, verify=verify, limits=limits),
        trust_env=False,
        **kwargs,
    )


__all__ = [
    "ALLOW_ENV",
    "EndpointBlocked",
    "GuardedSMTPMixin",
    "async_client",
    "async_transport",
    "check",
    "create_connection",
    "host_problem",
    "http_connection",
    "resolve",
    "tornado_resolver",
    "url_problem",
]
