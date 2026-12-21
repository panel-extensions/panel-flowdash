from __future__ import annotations

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets.abstract import AbstractToolset, ToolsetTool


class _CustomToolset(AbstractToolset):
    """In-memory toolset for testing tool name filtering and control-flow exceptions."""

    def __init__(self, names: list[str], exc: BaseException | None = None):
        self._names = names
        self._exc = exc

    @property
    def id(self) -> str | None:
        return "custom"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get_tools(self, ctx):
        return {
            name: ToolsetTool(
                toolset=self,
                tool_def=ToolDefinition(name=name, description=f"desc:{name}"),
                max_retries=1,
                args_validator=None,  # type: ignore[arg-type]
            )
            for name in self._names
        }

    async def call_tool(self, name, tool_args, ctx, tool):
        if self._exc is not None:
            raise self._exc
        return f"ok:{name}"
