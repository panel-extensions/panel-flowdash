"""Fetch public documents without delegating DNS, redirects or proxies to the client."""

import ipaddress
import json
import socket
import time
from posixpath import splitext
from urllib.robotparser import RobotFileParser

import httpx

from panel_flowdash.secret_store import valid_endpoint

AGENT = "FlowDash/1.0 (table importer)"
MAX_BYTES = 4_000_000
TYPES = {
    "text/html": "html",
    "application/xhtml+xml": "html",
    "text/csv": "csv",
    "text/tab-separated-values": "tsv",
    "application/json": "json",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.apache.parquet": "parquet",
    "application/x-parquet": "parquet",
}
FILES = set(TYPES.values()) - {"html"}


def file_kind(path):
    """Infer a supported data format from the URL path, never from a query or bare name."""
    suffix = splitext(path)[1].removeprefix(".").lower()
    return suffix if suffix in FILES else None


def _address(url, allow, deny):
    host = url.raw_host.decode().rstrip(".")

    def matches(domains):
        return any(host == d or host.endswith("." + d) for d in domains)

    if (
        not valid_endpoint(str(url.copy_with(query=None, fragment=None)))
        or url.port is not None
        or matches(deny)
        or (allow and not matches(allow))
    ):
        raise ValueError("URL not permitted")
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    for *_, sockaddr in addresses:
        ip = ipaddress.ip_address(sockaddr[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_loopback
            or str(ip) == "168.63.129.16"
            or (ip.version == 6 and (ip.sixtofour or ip.teredo))
        ):
            raise ValueError("Non-public address")
    return addresses[0][4][0]


def _body(response, limit, deadline):
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ValueError("Expected uncompressed response")
    data = bytearray()
    for chunk in response.iter_raw():
        if len(data) + len(chunk) > limit or time.monotonic() > deadline:
            raise ValueError("Download limit exceeded")
        data.extend(chunk)
    return bytes(data)


def provider_urls(provider, key, query, count, deadline):
    """Send the key only to the configured provider, never to its results or redirects."""
    if provider == "brave":
        method, url = "GET", "https://api.search.brave.com/res/v1/web/search"
        headers = {"X-Subscription-Token": key}
        options = {"params": {"q": query, "count": count}}
    else:
        method, url = "POST", "https://api.tavily.com/search"
        headers = {"Authorization": f"Bearer {key}"}
        options = {"json": {"query": query, "max_results": count}}
    headers.update({"User-Agent": AGENT, "Accept-Encoding": "identity"})
    with httpx.stream(
        method, url, headers=headers, timeout=8, trust_env=False, **options
    ) as response:
        response.raise_for_status()
        data = json.loads(_body(response, MAX_BYTES, deadline))
    if provider == "brave":
        data = data.get("web") or {}
    return [
        item["url"]
        for item in data.get("results") or []
        if isinstance(item, dict) and isinstance(item.get("url"), str)
    ]


class Fetcher:
    """One search, with a shared deadline and one robots policy per origin."""

    def __init__(self, allow=(), deny=()):
        self.allow = allow
        self.deny = deny
        self.deadline = time.monotonic() + 30
        self.policies = {}

    def fetch(self, target, *, robots=False):
        url = httpx.URL(target).copy_with(fragment=None)
        for _ in range(5):
            if time.monotonic() > self.deadline:
                raise TimeoutError("Search timed out")
            if len(str(url)) > 2048:
                raise ValueError("URL too long")
            address = _address(url, self.allow, self.deny)
            if not robots:
                policy_url = url.copy_with(path="/robots.txt", query=None, fragment=None)
                if policy_url not in self.policies:
                    policy = RobotFileParser()
                    rules = self.fetch(policy_url, robots=True)
                    policy.parse(rules.decode("utf-8-sig", "replace").splitlines())
                    self.policies[policy_url] = policy
                if not self.policies[policy_url].can_fetch("FlowDash", str(url)):
                    raise ValueError("Disallowed by robots.txt")
            # Pin the TCP destination. Host and TLS verification still use the original name.
            host = url.raw_host.decode()
            headers = {
                "User-Agent": AGENT,
                "Host": url.netloc.decode(),
                "Accept-Encoding": "identity",
            }
            with (
                httpx.Client(timeout=5, trust_env=False) as client,
                client.stream(
                    "GET",
                    url.copy_with(host=address),
                    headers=headers,
                    extensions={"sni_hostname": host},
                ) as response,
            ):
                if response.has_redirect_location:
                    url = url.join(response.headers["location"]).copy_with(fragment=None)
                    continue
                if robots and response.status_code in (404, 410):
                    return b""
                response.raise_for_status()
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if robots:
                    return _body(response, 512_000, self.deadline)
                kind = TYPES.get(mime)
                if mime in ("text/plain", "application/octet-stream"):
                    kind = file_kind(url.path)
                if not kind:
                    raise ValueError("Unsupported content type")
                return str(url), kind, _body(response, MAX_BYTES, self.deadline)
        raise ValueError("Too many redirects")
