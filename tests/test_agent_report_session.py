"""The assistant on a standalone report: it edits the report and never builds a dashboard."""

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND

from .test_agent_tools import WITH_FETCH, _app, scripted


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)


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
    app = _app(store, monkeypatch, components=WITH_FETCH, **agents)
    app._load_dashboard_sync(model.asset_id)
    return store, app, app._agent_session


async def test_what_a_report_session_builds_is_shown_in_the_report(monkeypatch):
    # Asked for a chart, the agent adds a source and a view, as on a dashboard.
    agent = create_agent(
        scripted(
            ("add_node", {"component": "P/srca", "name": "rows"}),
            ("add_node", {"component": "P/sink", "name": "table"}),
            ("connect", {"source": "rows.text", "target": "table.table"}),
        )
    )
    store, app, session = _open(monkeypatch, REPORT_KIND, agent=agent)
    await session.runner.run("Show the rows")
    calls = list(session.runner.state.tool_calls.values())
    assert [c.error for c in calls] == [None, None, None]
    editor = app._editor
    ids = {node: iid for iid, node in session.ops._names().items()}
    # The view is in the report; the source stays on the Dataflow canvas.
    assert [block.get("node") for block in editor.report["blocks"]] == [ids["table"]]
    assert "The report shows it" in str(calls[1].result)
    assert "The report shows it" not in str(calls[0].result)
    # Still the one report, and no dashboard was made.
    assert editor.dashboard.kind == REPORT_KIND
    assert [m.kind for m in store.list_assets("alice", kind=None)] == [REPORT_KIND]


@pytest.mark.parametrize("kind", [REPORT_KIND, DASHBOARD_KIND])
async def test_the_agent_is_told_it_edits_a_report_and_has_no_tile_tools(monkeypatch, kind):
    seen = {}
    _, _, session = _open(monkeypatch, kind, agent=create_agent(_seeing(seen)))
    await session.runner.run("Hi")
    report = kind == REPORT_KIND
    assert ("The open asset is the report 'Notes'" in seen["instructions"]) is report
    assert ("place_tile" in seen["tools"]) is not report
    assert ("arrange_tiles" in seen["tools"]) is not report
    assert {"add_node", "edit_report", "set_report"} <= seen["tools"]


async def test_an_explore_agent_is_not_told_about_the_report(monkeypatch):
    seen = {}
    _, _, session = _open(
        monkeypatch,
        REPORT_KIND,
        agent=create_agent("test"),
        explore_agent=create_explore_agent(_seeing(seen)),
    )
    await session.explore_runner.run("How many rows?")
    assert "The open dashboard is 'Notes'" in seen["instructions"]
    assert "The open asset is the report" not in seen["instructions"]
