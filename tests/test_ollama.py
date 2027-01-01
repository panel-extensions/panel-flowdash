"""Local models, exercised through the provider with no Ollama server."""

import json

import pytest

from panel_flowdash import ai, netguard
from panel_flowdash.secret_store import SecretError

pytest.importorskip("pydantic_ai")
pytest.importorskip("openai")

import httpx2 as httpx
from openai import BadRequestError
from pydantic_ai import Agent
from pydantic_ai.exceptions import UserError

from panel_flowdash._ollama import OllamaTransport
from panel_flowdash.agent import create_agent
from panel_flowdash.model_node import ModelService


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for key in ("OLLAMA_HOST", "OLLAMA_BASE_URL", "OLLAMA_API_KEY", netguard.ALLOW_ENV):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("gpu", "http://gpu:11434/v1"),
        ("gpu:8080", "http://gpu:8080/v1"),
        ("https://gpu", "https://gpu:11434/v1"),
        ("[2001:4860::1]:8080", "http://[2001:4860::1]:8080/v1"),
    ],
)
def test_ollama_host(monkeypatch, host, expected):
    monkeypatch.setenv("OLLAMA_HOST", host)
    assert ai.model_object(ai.ModelEntry("ollama:qwen"), None).base_url.rstrip("/") == expected


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("OLLAMA_BASE_URL", "http://localhost:11434/v1", "http://localhost:11434/v1"),
        ("OLLAMA_HOST", "localhost", "http://localhost:11434/v1"),
        ("OLLAMA_HOST", "[::1]", "http://[::1]:11434/v1"),
    ],
)
def test_ollama_default_port_accepts_loopback(monkeypatch, key, value, expected):
    monkeypatch.setenv(key, value)
    assert create_agent("ollama:qwen").model.base_url.rstrip("/") == expected


def test_ollama_requires_a_model_name():
    with pytest.raises(SecretError, match="model name"):
        create_agent("ollama:")


def test_unlisted_ollama_model_uses_the_same_server_and_checks(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "gpu")
    service = ModelService()
    model = service.model("ollama:qwen:7b")
    assert model.model_name == "qwen:7b"
    assert model.base_url.rstrip("/") == "http://gpu:11434/v1"
    monkeypatch.setenv("OLLAMA_HOST", "localhost:8000")
    with pytest.raises(SecretError):
        service.model("ollama:qwen:7b")


def test_ollama_endpoint_precedence(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "gpu")
    entry = ai.ModelEntry("ollama:qwen")
    fingerprint = ai.model_fingerprint(entry, None)
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://proxy.example/ollama/v1/")
    assert ai.model_fingerprint(entry, None) != fingerprint
    assert create_agent(entry.id).model.base_url.rstrip("/") == "https://proxy.example/ollama/v1"
    config = {"providers": {"ollama": {"base_url": "https://project.example/"}}}
    assert ai.model_object(entry, config).base_url.rstrip("/") == "https://project.example/v1"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("OLLAMA_HOST", "10.1.1.1"),
        ("OLLAMA_BASE_URL", "http://127.0.0.1:8000"),
        ("OLLAMA_BASE_URL", "http://localhost:8000"),
        ("OLLAMA_HOST", "[::1]:8000"),
        ("OLLAMA_HOST", "gpu:bad"),
        ("OLLAMA_BASE_URL", "file:///tmp/ollama"),
    ],
)
async def test_environment_endpoints_are_checked_before_use(monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(SecretError):
        ai.model_object(ai.ModelEntry("ollama:qwen"), None)

    async def unreachable(*args):
        pytest.fail("A refused server should never be contacted")

    assert not (await ai.check_key("ollama", fetch=unreachable)).ok
    assert not (await ai.list_models("ollama", fetch=unreachable)).ids


def _model(monkeypatch, respond):
    # Only the guarded transport can reach this server, including for /api/ps.
    monkeypatch.setattr(netguard, "async_transport", lambda **kw: httpx.MockTransport(respond))
    config = {"providers": {"ollama": {"base_url": "https://gpu.example/proxy/v1/"}}}
    return ai.model_object(ai.ModelEntry("ollama:qwen"), config)


def _answer(stream=False):
    choice = {
        "index": 0,
        "finish_reason": "stop",
        "delta" if stream else "message": {
            "role": "assistant",
            "content": "ok",
        },
    }
    data = {
        "id": "x",
        "created": 0,
        "model": "qwen",
        "choices": [choice],
        "object": "chat.completion.chunk" if stream else "chat.completion",
    }
    if stream:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n",
        )
    return httpx.Response(200, json=data)


@pytest.mark.parametrize("stream", [False, True])
async def test_context_is_checked_after_loading_and_rechecked_until_large_enough(
    monkeypatch, stream
):
    seen = []
    contexts = iter([4096, "32768"])

    def respond(request):
        seen.append(str(request.url))
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "other", "context_length": 65536},
                        {"model": "qwen:latest", "context_length": next(contexts)},
                    ]
                },
            )
        return _answer(stream)

    agent = Agent(_model(monkeypatch, respond))

    async def ask():
        if stream:
            async with agent.run_stream("Hello") as result:
                return await result.get_output()
        return (await agent.run("Hello")).output

    with pytest.raises(UserError, match=r"4,096.*OLLAMA_CONTEXT_LENGTH=16384"):
        await ask()
    assert await ask() == await ask() == "ok"
    assert agent.model.context_window == 32768
    chat = "https://gpu.example/proxy/v1/chat/completions"
    ps = "https://gpu.example/proxy/api/ps"
    assert seen == [chat, ps, chat, ps, chat]


@pytest.mark.parametrize(
    "loaded",
    [
        None,
        "busy",
        [{"name": "other", "context_length": 4096}],
        [{"name": "qwen:latest", "context_length": "unknown"}],
    ],
)
async def test_unknown_context_does_not_prevent_a_reply(monkeypatch, loaded):
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"models": loaded})
        return _answer()

    agent = Agent(_model(monkeypatch, respond))
    assert (await agent.run("Hello")).output == "ok"


async def test_context_request_propagates_a_blocked_endpoint(monkeypatch):
    def respond(request):
        if request.url.path.endswith("/api/ps"):
            raise netguard.EndpointBlocked("context endpoint blocked")
        return _answer()

    with pytest.raises(netguard.EndpointBlocked, match="context endpoint blocked"):
        await Agent(_model(monkeypatch, respond)).run("Hello")


@pytest.mark.parametrize(
    "body",
    [
        b"not JSON",
        b"[]",
        b'{"tools":[{"function":{"name":"describe"}}]}',
        b'{"model":"qwen","tools":[{"function":{"parameters":{}}}]}',
        b'{"model":"qwen","tools":[null]}',
    ],
)
async def test_unrecognized_requests_preserve_the_server_error(body):
    error = httpx.Response(400, text="bad request")
    transport = OllamaTransport(httpx.MockTransport(lambda request: error))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.post("http://localhost:11434/v1/chat/completions", content=body)
    assert response.status_code == 400
    assert response.text == "bad request"


@pytest.mark.parametrize("status,stream", [(200, True), (400, True), (400, False)])
async def test_malformed_tool_arguments_go_back_to_the_model(monkeypatch, status, stream):
    bodies = []
    raw = '{"table":"t","changes":{"nested":"}"}'
    error = {"error": {"message": f"error parsing tool call: raw='{raw}', err=unexpected end"}}

    def respond(request):
        if request.method == "GET":
            return httpx.Response(404)
        bodies.append(json.loads(request.content))
        if len(bodies) > 1:
            return _answer(stream)
        if status != 200:
            return httpx.Response(status, json=error)
        first = {"choices": [{"index": 0, "delta": {"role": "assistant", "reasoning": "Edit."}}]}
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(first)}\n\ndata: {json.dumps(error)}\n\n",
        )

    def update(table: str, changes: dict):
        pytest.fail("Invalid JSON must not execute a tool")

    def describe(table: str):
        pytest.fail("A shared argument must not select the wrong tool")

    agent = Agent(_model(monkeypatch, respond), tools=[update, describe])
    if stream:
        async with agent.run_stream("Edit") as result:
            assert await result.get_output() == "ok"
    else:
        assert (await agent.run("Edit")).output == "ok"
    call, result = bodies[1]["messages"][-2:]
    function = call["tool_calls"][0]["function"]
    assert function["name"] == "update"
    assert json.loads(function["arguments"])["INVALID_JSON"] == raw
    assert "Invalid JSON" in result["content"]


async def test_streamed_repair_follows_previous_calls_across_chunks(monkeypatch):
    first = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0}, {"index": 1}]}}]}
    error = {"error": "error parsing tool call: raw='{\"table\":', err=bad"}

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield f"data: {json.dumps(first)}\r\n\r\ndat".encode()
            yield f"a: {json.dumps(error)}\r\n\r\n".encode()

    def respond(request):
        return httpx.Response(200, headers={"content-type": "Text/Event-Stream"}, stream=Chunks())

    model = _model(monkeypatch, respond)
    tool = {"name": "describe", "parameters": {"properties": {"table": {}}}}
    stream = await model.client.chat.completions.create(
        model="qwen", messages=[], tools=[{"type": "function", "function": tool}], stream=True
    )
    calls = [call async for chunk in stream for call in chunk.choices[0].delta.tool_calls]
    assert [call.index for call in calls] == [0, 1, 2]
    assert calls[-1].function.name == "describe"


@pytest.mark.parametrize("raw", ['{"name":"x"', '{"other":1', "", '{"update_only":"valid"}'])
async def test_errors_without_one_unambiguous_invalid_call_are_not_repaired(monkeypatch, raw):
    error = f"error parsing tool call: raw='{raw}', err=bad"
    model = _model(
        monkeypatch, lambda request: httpx.Response(400, json={"error": {"message": error}})
    )

    tools = [
        {
            "type": "function",
            "function": {
                "name": name,
                "parameters": {"properties": {"name": {}, f"{name}_only": {}}},
            },
        }
        for name in ("update", "remove")
    ]
    with pytest.raises(BadRequestError, match="error parsing tool call"):
        await model.client.chat.completions.create(model="qwen", messages=[], tools=tools)
