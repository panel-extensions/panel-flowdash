"""Low-level HTTP request and peer IP helpers shared by auth and admin access."""

from __future__ import annotations

import ipaddress
import socket
import typing as t


def real_request(request: t.Any) -> t.Any:
    """Return the HTTP request behind Bokeh's request proxy.

    The proxy's headers and cookies come from the session token's payload,
    which the client can write unless sessions are signed; the underlying
    request is what the server actually received.
    """
    try:
        from bokeh.server.contexts import _RequestProxy
    except ImportError:
        return request
    # Panel replaces bokeh.server.contexts._RequestProxy with a subclass
    # (panel.io.server.RequestProxy) while generate_session still constructs
    # the original Bokeh class, so unwrap any class in its MRO.
    proxy_types = tuple(cls for cls in _RequestProxy.__mro__ if cls is not object)
    while isinstance(request, proxy_types):
        request = request._request
    return request


def request_header(headers: t.Mapping[str, t.Any], name: str) -> str | None:
    """Return the value of HTTP header *name* (case-insensitive), or ``None``."""
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return ",".join(value) if isinstance(value, list) else str(value)
    return None


def parse_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IP address string, unwrapping IPv4-mapped IPv6 addresses."""
    try:
        address = ipaddress.ip_address(text.strip().strip("[]").split("%")[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def socket_peer(request: t.Any) -> str | None:
    """Return the IP address of the socket that sent *request*, or ``None`` if it has none.

    It is the TCP peer as Tornado accepted it, which ``--use-xheaders``
    does not rewrite; a Unix socket has no IP address.
    """
    context = getattr(getattr(request, "connection", None), "context", None)
    if getattr(context, "address_family", None) not in (socket.AF_INET, socket.AF_INET6):
        return None
    address = getattr(context, "address", None)
    if not address:
        return None
    return str(address[0])
