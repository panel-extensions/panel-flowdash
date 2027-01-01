"""FlowDash's outbound connections reach only public addresses unless the operator allows more."""

import http.server
import socket
import threading

import pytest

from panel_flowdash import netguard
from panel_flowdash.ai import _fetch_body
from panel_flowdash.netguard import ALLOW_ENV, EndpointBlocked


@pytest.fixture(autouse=True)
def no_allowlist(monkeypatch):
    monkeypatch.delenv(ALLOW_ENV, raising=False)


@pytest.fixture
def dns(monkeypatch):
    """Answer lookups of made-up names with the addresses a test gives them."""
    answers: dict[str, list[str]] = {}
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host not in answers:
            return real(host, port, *args, **kwargs)
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port or 0, 0, 0) if ":" in ip else (ip, port or 0),
            )
            for ip in answers[host]
        ]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return answers


@pytest.fixture
def local_server():
    """An HTTP server on 127.0.0.1 that records requests and answers with *body*."""
    seen: list[tuple[str, str | None]] = []
    state = {"body": b"{}", "headers": {}, "request_headers": None}

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            seen.append((self.path, self.headers.get("Host")))
            state["request_headers"] = self.headers
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            for name, value in state["headers"].items():
                self.send_header(name, value)
            body = state.get("routes", {}).get(self.path, state["body"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.seen, server.state = seen, state
    yield server
    server.shutdown()
    server.server_close()


def _message():
    from panel_flowdash.delivery import DeliveryMessage, Recipient

    recipient = Recipient("alice", email="alice@example.org")
    return DeliveryMessage("s1", {"id": "a1"}, "Report", "See it", None, [recipient])


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",
        "fd12::1",
        "0.0.0.0",
        "169.254.169.254",
        "168.63.129.16",
        "100.100.100.200",
        "fd00:ec2::254",
        "fe80::1",
        "2002:7f00:1::",
    ],
)
def test_private_loopback_and_metadata_addresses_are_refused(ip):
    with pytest.raises(EndpointBlocked):
        netguard.check("host.example", ip)


def test_public_addresses_are_allowed():
    for ip in ("93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"):
        netguard.check("example.com", ip)


def test_the_operator_allows_networks_and_hosts_but_never_metadata(monkeypatch):
    monkeypatch.setenv(ALLOW_ENV, "10.0.0.0/8, ollama.internal .corp.example")
    netguard.check("anything", "10.9.8.7")
    netguard.check("ollama.internal", "192.168.5.5")
    netguard.check("mcp.corp.example", "172.20.0.1")
    with pytest.raises(EndpointBlocked):
        netguard.check("other.example", "192.168.5.5")
    monkeypatch.setenv(ALLOW_ENV, "*")
    netguard.check("anything", "127.0.0.1")
    for ip in (
        "169.254.169.254",
        "168.63.129.16",
        "fd00:ec2::254",
        "64:ff9b::169.254.169.254",
        "::ffff:0:169.254.169.254",
        "::169.254.169.254",
    ):
        with pytest.raises(EndpointBlocked):
            netguard.check("anything", ip)
    netguard.check("anything", "64:ff9b::10.0.0.1")


def test_a_name_with_any_private_answer_is_refused(dns):
    dns["mixed.example"] = ["93.184.215.14", "127.0.0.1"]
    with pytest.raises(EndpointBlocked):
        netguard.resolve("mixed.example", 443)
    dns["public.example"] = ["93.184.215.14"]
    assert netguard.resolve("public.example", 443) == [(socket.AF_INET, "93.184.215.14")]


def test_literal_hosts_are_refused_without_a_lookup(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up"))
    for url in (
        "http://127.0.0.1:8000/mcp",
        "http://localhost/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
    ):
        assert netguard.url_problem(url), url
    assert netguard.url_problem("https://mcp.example.com/mcp") is None
    assert netguard.host_problem("192.168.1.10")
    assert netguard.host_problem("smtp.example.com") is None


async def test_the_http_client_connects_to_the_checked_address(dns, local_server, monkeypatch):
    pytest.importorskip("httpx2")
    port = local_server.server_address[1]
    dns["rebound.example"] = ["127.0.0.1"]
    async with netguard.async_client() as client:
        assert client.trust_env is False
        with pytest.raises(EndpointBlocked):
            await client.get(f"http://rebound.example:{port}/x")
    assert local_server.seen == []

    monkeypatch.setenv(ALLOW_ENV, "rebound.example")
    async with netguard.async_client() as client:
        response = await client.get(f"http://rebound.example:{port}/x")
    assert response.status_code == 200
    assert local_server.seen == [("/x", f"rebound.example:{port}")]


async def test_the_http_client_caps_response_bodies(local_server, monkeypatch):
    httpx2 = pytest.importorskip("httpx2")

    monkeypatch.setenv(ALLOW_ENV, "127.0.0.1")
    local_server.state["body"] = b"x" * 2048
    url = f"http://127.0.0.1:{local_server.server_address[1]}/big"
    async with netguard.async_client(max_bytes=1024) as client:
        with pytest.raises(httpx2.DecodingError):
            await client.get(url)
    async with netguard.async_client(max_bytes=4096) as client:
        assert len((await client.get(url)).content) == 2048


async def test_the_http_client_refuses_compressed_bodies_when_capped(local_server, monkeypatch):
    import gzip

    httpx2 = pytest.importorskip("httpx2")

    monkeypatch.setenv(ALLOW_ENV, "127.0.0.1")
    local_server.state["body"] = gzip.compress(b"x" * 200_000)
    local_server.state["headers"] = {"Content-Encoding": "gzip"}
    assert len(local_server.state["body"]) < 1024
    url = f"http://127.0.0.1:{local_server.server_address[1]}/bomb"
    async with netguard.async_client(max_bytes=1024) as client:
        with pytest.raises(httpx2.DecodingError):
            await client.get(url)
    assert local_server.state["request_headers"]["Accept-Encoding"] == "identity"


async def test_the_http_client_reports_lookup_failures_as_connect_errors(monkeypatch):
    httpx2 = pytest.importorskip("httpx2")

    def fail(*args, **kwargs):
        raise socket.gaierror("no such name")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    async with netguard.async_client() as client:
        with pytest.raises(httpx2.ConnectError):
            await client.get("http://nowhere.example/")


def test_the_http_client_keeps_httpx2s_pool_limits():
    pytest.importorskip("httpcore2")
    pool = netguard.async_transport()._pool
    assert (pool._max_connections, pool._max_keepalive_connections) == (100, 20)
    assert pool._keepalive_expiry == 5.0


def test_trailing_dots_and_case_do_not_hide_localhost():
    from panel_flowdash.oauth import allowed_endpoint

    for url in (
        "https://localhost./token",
        "https://sub.localhost./token",
        "https://LOCALHOST/token",
    ):
        assert not allowed_endpoint(url, allow_loopback=False), url


async def test_mcp_http_transport_uses_the_guarded_client(local_server):
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.agent.mcp import _guarded_http_client

    async with _guarded_http_client() as client:
        with pytest.raises(EndpointBlocked):
            await client.get(f"http://127.0.0.1:{local_server.server_address[1]}/mcp")
    assert local_server.seen == []


async def test_oauth_discovery_refuses_private_and_mapped_loopback_servers(dns):
    pytest.importorskip("mcp.client.auth")
    from panel_flowdash import oauth_client
    from panel_flowdash.oauth import OAuthError, allowed_endpoint

    assert not allowed_endpoint("https://[::ffff:127.0.0.1]/token", allow_loopback=False)
    dns["mcp.example"] = ["10.0.0.7"]
    with pytest.raises(OAuthError, match="private network"):
        await oauth_client.discover("https://mcp.example/mcp")


async def test_oauth_discovery_refuses_metadata_pointing_at_private_hosts(dns, monkeypatch):
    """A public MCP server can't send FlowDash's next requests to a private address."""
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("mcp.client.auth")
    from panel_flowdash import oauth_client
    from panel_flowdash.oauth import OAuthError

    url = "https://remote.example/mcp"
    documents = {
        "/.well-known/oauth-protected-resource": {
            "resource": url,
            "authorization_servers": ["https://auth.example"],
        }
    }
    guarded = netguard.async_transport(max_bytes=oauth_client.MAX_RESPONSE_BYTES)

    class Transport(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.host == "remote.example":
                for prefix, document in documents.items():
                    if request.url.path.startswith(prefix):
                        return httpx2.Response(200, json=document)
                return httpx2.Response(404)
            return await guarded.handle_async_request(request)

    monkeypatch.setattr(
        oauth_client, "_client", lambda *a: httpx2.AsyncClient(transport=Transport())
    )
    dns["auth.example"] = ["192.168.7.7"]
    with pytest.raises(OAuthError, match="private network"):
        await oauth_client.discover(url)

    documents["/.well-known/oauth-protected-resource"]["authorization_servers"] = [
        "https://remote.example"
    ]
    documents["/.well-known/oauth-authorization-server"] = {
        "issuer": "https://remote.example",
        "authorization_endpoint": "https://remote.example/authorize",
        "token_endpoint": "https://10.1.2.3/token",
        "code_challenge_methods_supported": ["S256"],
    }
    with pytest.raises(OAuthError, match="private network"):
        await oauth_client.discover(url)


def test_webhook_refuses_private_targets_without_connecting(dns, local_server, monkeypatch):
    from panel_flowdash.delivery import DeliveryError, WebhookDelivery

    message = _message()
    port = local_server.server_address[1]
    dns["hook.example"] = ["127.0.0.1"]
    for url in (f"http://127.0.0.1:{port}/hook", f"http://hook.example:{port}/hook"):
        with pytest.raises(DeliveryError, match="not allowed"):
            WebhookDelivery(url, "ops")(message)
    assert local_server.seen == []

    monkeypatch.setenv(ALLOW_ENV, "hook.example")
    # A proxy would get the absolute URL; the webhook goes straight to the checked address.
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
    WebhookDelivery(f"http://hook.example:{port}/hook", "ops")(message)
    assert local_server.seen == [("/hook", f"hook.example:{port}")]


def test_webhook_connection_errors_do_not_reach_the_history(monkeypatch):
    from panel_flowdash.delivery import DeliveryError, WebhookDelivery

    monkeypatch.setenv(ALLOW_ENV, "127.0.0.1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(DeliveryError) as info:
        WebhookDelivery(f"http://127.0.0.1:{port}/hook", "ops")(_message())
    assert str(info.value) == "Webhook 'ops' could not be reached."


def test_webhook_and_smtp_settings_refuse_literal_private_hosts(monkeypatch):
    from panel_flowdash.project import ProjectError, parse_project

    for text in (
        "delivery:\n  webhooks:\n    ops: http://10.0.0.5/hook\n",
        "delivery:\n  smtp:\n    host: 127.0.0.1\n    security: none\n",
    ):
        with pytest.raises(ProjectError, match=ALLOW_ENV):
            parse_project(text)
    monkeypatch.setenv(ALLOW_ENV, "10.0.0.5 127.0.0.1")
    for text in (
        "delivery:\n  webhooks:\n    ops: http://10.0.0.5/hook\n",
        "delivery:\n  smtp:\n    host: 127.0.0.1\n    security: none\n",
    ):
        parse_project(text)


def test_smtp_refuses_a_name_on_a_private_network(dns, monkeypatch):
    from panel_flowdash.delivery import DeliveryError, SMTPDelivery, SMTPSettings

    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("connected"))
    dns["smtp.example"] = ["192.168.0.25"]
    message = _message()
    with pytest.raises(DeliveryError, match="not allowed"):
        SMTPDelivery(SMTPSettings("smtp.example", 25, security="none"))(message)


def test_smtp_connection_errors_do_not_reach_the_history(monkeypatch):
    from panel_flowdash.delivery import DeliveryError, SMTPDelivery, SMTPSettings

    monkeypatch.setenv(ALLOW_ENV, "127.0.0.1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    message = _message()
    with pytest.raises(DeliveryError) as info:
        SMTPDelivery(SMTPSettings("127.0.0.1", port, security="none"))(message)
    assert str(info.value) == "The SMTP server 127.0.0.1 could not be reached."


def test_mcp_http_url_must_not_be_a_private_address(monkeypatch):
    from panel_flowdash.project import ProjectError, parse_project

    text = "mcp:\n  servers:\n    internal:\n      transport: http\n      url: {}\n"
    for url in ("http://169.254.169.254/mcp", "http://10.0.0.5/mcp", "http://localhost:9000/mcp"):
        with pytest.raises(ProjectError, match="url"):
            parse_project(text.format(url))
    parse_project(text.format("https://mcp.example.com/mcp"))
    monkeypatch.setenv(ALLOW_ENV, "10.0.0.0/8")
    parse_project(text.format("http://10.0.0.5/mcp"))


def test_ai_base_url_must_be_public_except_ollamas_default(monkeypatch):
    from panel_flowdash.project import ProjectError, parse_project

    text = "ai:\n  providers:\n    {}:\n      base_url: {}\n"
    with pytest.raises(ProjectError, match="base_url"):
        parse_project(text.format("openai", "http://10.0.0.5/v1"))
    with pytest.raises(ProjectError, match="base_url"):
        parse_project(text.format("ollama", "http://192.168.1.20:11434"))
    parse_project(text.format("ollama", "http://127.0.0.1:11434"))
    monkeypatch.setenv(ALLOW_ENV, "192.168.1.20")
    parse_project(text.format("ollama", "http://192.168.1.20:11434"))


async def test_ai_requests_to_a_configured_url_are_guarded(dns, local_server, monkeypatch):
    from panel_flowdash import ai
    from panel_flowdash.ai import check_key, list_models

    monkeypatch.setattr(ai, "_fetch_body", _fetch_body)
    dns["llm.example"] = ["127.0.0.1"]
    base = f"http://llm.example:{local_server.server_address[1]}/v1"
    result = await list_models("ollama", base_url=base)
    assert not result.ids and ALLOW_ENV in result.message
    check = await check_key("ollama", base_url=base)
    assert not check.ok and ALLOW_ENV in check.message
    assert local_server.seen == []

    monkeypatch.setenv(ALLOW_ENV, "llm.example")
    local_server.state["body"] = b'{"models": [{"name": "llama4"}]}'
    assert (await list_models("ollama", base_url=base)).ids == ("ollama:llama4",)
    assert local_server.seen == [("/api/tags", f"llm.example:{local_server.server_address[1]}")]


async def test_ollama_chat_and_context_use_the_guarded_client(dns, local_server, monkeypatch):
    pydantic_ai = pytest.importorskip("pydantic_ai")
    pytest.importorskip("openai")
    from panel_flowdash import ai

    dns["llm.example"] = ["127.0.0.1"]
    host = f"llm.example:{local_server.server_address[1]}"
    config = {"providers": {"ollama": {"base_url": f"http://{host}"}}}
    model = ai.model_object(ai.ModelEntry("ollama:qwen"), config)
    with pytest.raises(EndpointBlocked):
        await model.client.with_options(max_retries=0).chat.completions.create(
            model="qwen", messages=[]
        )
    assert local_server.seen == []

    monkeypatch.setenv(ALLOW_ENV, "llm.example")
    local_server.state["routes"] = {
        "/v1/chat/completions": (
            b'{"id":"x","model":"qwen","created":0,"object":"chat.completion",'
            b'"choices":[{"index":0,"finish_reason":"stop",'
            b'"message":{"role":"assistant","content":"ok"}}]}'
        ),
        "/api/ps": b'{"models":[{"name":"qwen:latest","context_length":32768}]}',
    }
    assert (await pydantic_ai.Agent(model).run("Hello")).output == "ok"
    assert model.context_window == 32768
    assert local_server.seen == [("/v1/chat/completions", host), ("/api/ps", host)]


async def test_ai_model_requests_go_through_the_guarded_client(dns, local_server, monkeypatch):
    pytest.importorskip("pydantic_ai")
    pytest.importorskip("openai")
    from panel_flowdash import ai

    port = local_server.server_address[1]
    dns["llm.example"] = ["127.0.0.1"]
    provider = {"api_key": "sk-test", "base_url": f"https://llm.example:{port}/v1"}
    config = {"providers": {"openai": provider}}
    monkeypatch.setattr(ai, "resolve_provider_key", lambda key: key)
    model = ai.model_object(ai.ModelEntry("openai:gpt-test"), config)
    with pytest.raises(Exception) as info:
        await model.client.with_options(max_retries=0).models.list()
    chain, error = [], info.value
    while error is not None:
        chain.append(error)
        error = error.__cause__ or error.__context__
    assert any(isinstance(e, EndpointBlocked) for e in chain), chain
    assert local_server.seen == []

    # The test server speaks plain HTTP, allowed for a local gateway but not a public name.
    provider["base_url"] = f"http://127.0.0.1:{port}/v1"
    monkeypatch.setenv(ALLOW_ENV, "127.0.0.1")
    local_server.state["body"] = b'{"object": "list", "data": []}'
    model = ai.model_object(ai.ModelEntry("openai:gpt-test"), config)
    await model.client.models.list()
    assert local_server.seen == [("/v1/models", f"127.0.0.1:{port}")]
