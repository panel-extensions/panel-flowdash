"""Ollama's OpenAI-compatible API. Imported by ai only when building an Ollama model."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2 as httpx
from pydantic_ai.exceptions import UserError
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_core import from_json

from panel_flowdash import netguard

logger = logging.getLogger(__name__)

# Ollama silently truncates long prompts, dropping instructions and tool definitions first.
MIN_CONTEXT = 16_384
TOOL_CALL_ERROR = re.compile(r"error parsing tool call: raw='(?P<raw>.*)', err=", re.DOTALL)


def _top_level_keys(raw: str) -> set[str]:
    """Read the outer keys even when the last value is missing or incomplete."""
    keys = set()
    depth = i = 0
    while i < len(raw):
        char = raw[i]
        i += 1
        if char == '"':
            try:
                value, i = json.decoder.scanstring(raw, i)
            except ValueError:
                break
            if depth == 1 and raw[i:].lstrip().startswith(":"):
                keys.add(value)
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
    return keys


def _malformed_call(data: dict, tools: dict[str, set[str]], index: int = 0) -> dict | None:
    error = data.get("error")
    message = error.get("message") if isinstance(error, dict) else error
    if not isinstance(message, str) or not (match := TOOL_CALL_ERROR.search(message)):
        return None
    raw = match["raw"]
    # A synthetic call must fail validation, never execute a tool from an error message.
    try:
        from_json(raw)
    except ValueError:
        keys = _top_level_keys(raw)
    else:
        return None
    # Ollama omits the tool name. Never guess between tools with overlapping arguments.
    fits = [name for name, params in tools.items() if keys and keys <= params]
    if len(fits) != 1:
        return None
    return {
        "index": index,
        "id": f"call_malformed_{index}",
        "type": "function",
        "function": {"name": fits[0], "arguments": raw},
    }


def _completion(model: str, call: dict, stream: bool) -> dict:
    return {
        "id": "malformed",
        "created": 0,
        "model": model,
        "object": "chat.completion.chunk" if stream else "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "delta" if stream else "message": {"role": "assistant", "tool_calls": [call]},
            }
        ],
    }


def _event(model: str, call: dict) -> bytes:
    return f"data: {json.dumps(_completion(model, call, True))}\n\ndata: [DONE]\n\n".encode()


class _RepairedStream(httpx.AsyncByteStream):
    def __init__(self, response: httpx.Response, tools: dict[str, set[str]], model: str):
        self.response = response
        self.tools = tools
        self.model = model

    async def __aiter__(self) -> AsyncIterator[bytes]:
        index = 0
        async for line in self.response.aiter_lines():
            if line.startswith("data: {"):
                try:
                    data = json.loads(line[6:])
                except ValueError:
                    data = {}
                if call := _malformed_call(data, self.tools, index):
                    yield _event(self.model, call)
                    return
                for choice in data.get("choices") or []:
                    for call in (choice.get("delta") or {}).get("tool_calls") or []:
                        index = max(index, (call.get("index") or 0) + 1)
            yield (line + "\n").encode()

    async def aclose(self) -> None:
        await self.response.aclose()


class OllamaTransport(httpx.AsyncBaseTransport):
    """Return malformed arguments to pydantic-ai for its normal tool validation and retry.

    Ollama sends a parse error instead of the call, sometimes after streaming
    part of the answer, when retrying the whole request is no longer possible.
    """

    def __init__(self, transport: httpx.AsyncBaseTransport):
        self.transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.transport.handle_async_request(request)
        streaming = "text/event-stream" in response.headers.get("content-type", "").lower()
        if (
            (not response.is_error and not streaming)
            or request.method != "POST"
            or not request.url.path.endswith("/chat/completions")
        ):
            return response
        try:
            body = json.loads(request.content)
            model = body["model"]
            tools = {
                f["name"]: set((f.get("parameters") or {}).get("properties") or ())
                for tool in body.get("tools") or []
                if (f := tool.get("function"))
            }
        except (ValueError, KeyError, TypeError, AttributeError, httpx.RequestNotRead):
            return response
        if not tools:
            return response
        if response.is_error:
            await response.aread()
            try:
                data = response.json()
            except ValueError:
                return response
            if not isinstance(data, dict) or not (call := _malformed_call(data, tools)):
                return response
            if body.get("stream"):
                return httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, content=_event(model, call)
                )
            return httpx.Response(200, json=_completion(model, call, False))
        headers = response.headers.copy()
        for header in ("content-length", "content-encoding"):
            headers.pop(header, None)
        return httpx.Response(
            response.status_code,
            headers=headers,
            extensions=response.extensions,
            stream=_RepairedStream(response, tools, model),
        )

    async def aclose(self) -> None:
        await self.transport.aclose()


class LocalModel(OllamaModel):
    """Check the context Ollama actually allocated once the first request loads the model."""

    def __init__(self, name: str, base_url: str, api_key: str | None, *, guarded: bool):
        transport = netguard.async_transport() if guarded else httpx.AsyncHTTPTransport()
        self._http = httpx.AsyncClient(
            transport=OllamaTransport(transport),
            trust_env=False,
            timeout=httpx.Timeout(600, connect=10),
        )
        self._ps_url = base_url.removesuffix("/v1") + "/api/ps"
        self._loaded_context: int | None = None
        provider = OllamaProvider(base_url=base_url, api_key=api_key, http_client=self._http)
        super().__init__(name, provider=provider)

    @property
    def context_window(self) -> int | None:
        return self._loaded_context or super().context_window

    async def _check_context(self) -> None:
        if self._loaded_context is not None:
            return
        try:
            response = await self._http.get(self._ps_url, timeout=5)
            data = response.json() if response.is_success else None
        except (httpx.HTTPError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.debug("Ollama did not report a context length (%s)", type(exc).__name__)
            return
        loaded = data.get("models") if isinstance(data, dict) else None
        if not isinstance(loaded, list):
            return
        name = self.model_name
        if ":" not in name.rsplit("/", 1)[-1]:
            name += ":latest"
        for item in loaded:
            if not isinstance(item, dict) or name not in (item.get("name"), item.get("model")):
                continue
            size = item.get("context_length")
            if isinstance(size, str):
                try:
                    size = int(size)
                except ValueError:
                    return
            if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
                return
            if size < MIN_CONTEXT:
                raise UserError(
                    f"Ollama loaded {name} with a context of {size:,} tokens and silently cuts "
                    f"longer prompts. Restart it with OLLAMA_CONTEXT_LENGTH={MIN_CONTEXT} or more, "
                    "or raise num_ctx in the model's Modelfile."
                )
            self._loaded_context = size
            return

    async def request(self, *args: Any, **kwargs: Any):
        response = await super().request(*args, **kwargs)
        await self._check_context()
        return response

    @asynccontextmanager
    async def request_stream(self, *args: Any, **kwargs: Any):
        async with super().request_stream(*args, **kwargs) as response:
            await self._check_context()
            yield response
