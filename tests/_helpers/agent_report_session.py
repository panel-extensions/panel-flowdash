import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore, register
from panel_flowdash.config_check import CheckWarning
from tests._helpers.agent import WITH_FETCH, _app


@register(page=False, component=True, sidebar=True, title="Sidebar control")
def _sidebar_control(config):
    return "control"


@register(
    page=False,
    component=True,
    title="Warn sink",
    requires=[{"key": "table", "type": "str", "required": False}],
    check_config=lambda _cfg, _in: [CheckWarning("missing title")],
)
def _warn_sink(config):
    return "warn"


REPORT_COMPONENTS = {
    **WITH_FETCH,
    "P/control": _sidebar_control,
    "P/warn_sink": _warn_sink,
}


def _seeing(seen):
    """A model that notes the tools and instructions of its request, and answers."""

    def model(messages, info):
        seen["tools"] = {tool.name for tool in info.function_tools}
        seen["instructions"] = info.instructions or ""
        return ModelResponse(parts=[TextPart("ok")])

    async def stream(messages, info):
        model(messages, info)
        yield "ok"

    return FunctionModel(model, stream_function=stream)


def _open(monkeypatch, kind, **agents):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Notes", kind=kind)
    app = _app(store, monkeypatch, components=REPORT_COMPONENTS, **agents)
    app._load_dashboard_sync(model.asset_id)
    return store, app, app._agent_session
