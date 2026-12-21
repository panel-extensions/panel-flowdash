"""The command palette as front-end actions: the agent runs what the palette offers."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import RunState
from panel_agents.adapters.pydantic_ai import ActionToolset, AgentRunner
from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.actions import palette_actions
from tests._helpers.agent import WITH_FETCH, _app, scripted


@pytest.fixture
async def app(monkeypatch):
    store = MemoryAssetStore()
    store.create_asset("alice", "Mine")
    return _app(store, monkeypatch)


async def test_commands_are_the_palettes_items(app):
    registry = palette_actions(app)
    listed = {c["id"] for c in registry["list_commands"].function()}
    assert "action:theme" in listed
    assert any(cid.startswith("dashboard:") for cid in listed)
    assert [c["id"] for c in registry["list_commands"].function("theme")] == ["action:theme"]


async def test_running_a_command_takes_the_palettes_path(app):
    registry = palette_actions(app)
    dark = app._page.dark_theme
    assert await registry.invoke("run_command", {"command": "action:theme"}) == (
        f"Ran 'Switch to {'light' if dark else 'dark'} theme'."
    )
    assert app._page.dark_theme is not dark


async def test_commands_the_palette_does_not_offer_are_refused(app):
    registry = palette_actions(app)
    with pytest.raises(ValueError, match="does not offer 'action:save'"):
        await registry.invoke("run_command", {"command": "action:save"})


async def test_an_agent_drives_the_palette(app):
    agent = Agent(
        scripted(
            ("list_commands", {"query": "theme"}), ("run_command", {"command": "action:theme"})
        ),
        toolsets=[ActionToolset(palette_actions(app))],
    )
    dark = app._page.dark_theme
    output = await AgentRunner(agent, RunState(flush_interval=0)).run("Toggle the theme")
    assert output.startswith("Done: Ran 'Switch to")
    assert app._page.dark_theme is not dark


def test_saving_through_the_palette_needs_approval_too():
    from panel_flowdash.agent.tools import approval_policy

    policy = approval_policy()
    assert policy.requires_approval("run_command", {"command": "action:save"})
    assert not policy.requires_approval("run_command", {"command": "action:refresh"})


@pytest.mark.parametrize("approved", [True, False])
async def test_an_agent_saving_through_the_palette_waits_for_approval(monkeypatch, approved):
    from panel_flowdash.agent.tools import approval_policy
    from tests._helpers.agent import _resolve

    store = MemoryAssetStore()
    mine = store.create_asset("alice", "Mine")
    app = _app(store, monkeypatch)
    app._load_dashboard_sync(mine.asset_id, edit=True)
    app._editor.add_component("T/number")
    agent = Agent(
        scripted(("run_command", {"command": "action:save"})),
        toolsets=[ActionToolset(palette_actions(app))],
    )
    runner = AgentRunner(agent, RunState(flush_interval=0), approval_policy=approval_policy())
    _resolve(runner.state, approved)
    await runner.run("Save")
    (request,) = runner.state.approvals.values()
    assert request.args == {"command": "action:save"}
    stored = store._load_any(mine.asset_id)
    assert [i.component_id for i in stored.items] == (["T/number"] if approved else [])


async def test_adding_a_sensitive_component_from_the_palette_needs_approval(monkeypatch):
    from panel_flowdash.agent.live import LiveDashboardOps
    from panel_flowdash.agent.tools import approval_policy

    app = _app(MemoryAssetStore(), monkeypatch, components=WITH_FETCH)
    policy = approval_policy(sensitive_components=["T/fetch"], ops=LiveDashboardOps(app))
    assert policy.requires_approval("run_command", {"command": "component:T/fetch"})
    assert policy.requires_approval("run_command", {"command": "component:Old/fetch"})
    assert not policy.requires_approval("run_command", {"command": "component:T/number"})


async def test_commands_keep_to_the_dashboard_the_request_was_sent_on(monkeypatch):
    from panel_flowdash.agent.live import LiveDashboardOps
    from panel_flowdash.agent.tools import FlowDashDeps

    store = MemoryAssetStore()
    first = store.create_asset("alice", "First")
    second = store.create_asset("alice", "Second")
    app = _app(store, monkeypatch)
    app._load_dashboard_sync(first.asset_id, edit=True)
    deps = FlowDashDeps(LiveDashboardOps(app))
    registry = palette_actions(app, deps=deps)
    deps.start_request()
    commands = {entry["id"] for entry in await registry.invoke("list_commands", {})}
    assert "action:refresh" in commands
    assert not {f"dashboard:{second.asset_id}", "action:home", "action:create_report"} & commands
    with pytest.raises(ValueError):
        await registry.invoke("run_command", {"command": f"dashboard:{second.asset_id}"})
    app._load_dashboard_sync(second.asset_id, edit=True)
    output = await registry.invoke("run_command", {"command": "component:T/number"})
    assert "switched to another dashboard" in output
    assert app._editor._tile_items == []


async def test_a_run_with_tools_and_palette_commands_is_one_turn(monkeypatch):
    """Without start_request, a run's pin is kept across dashboard tools and palette commands."""
    from panel_flowdash.agent.live import LiveDashboardOps
    from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset

    store = MemoryAssetStore()
    mine = store.create_asset("alice", "Mine")
    app = _app(store, monkeypatch)
    app._load_dashboard_sync(mine.asset_id, edit=True)
    deps = FlowDashDeps(LiveDashboardOps(app))
    agent = Agent(
        scripted(
            ("add_node", {"component": "T/number", "name": "first"}),
            ("run_command", {"command": "component:T/number"}),
            ("add_node", {"component": "T/number", "name": "last"}),
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset(), ActionToolset(palette_actions(app, deps=deps))],
    )
    runner = AgentRunner(agent, RunState(flush_interval=0), deps=deps)
    await runner.run("Add three numbers")
    editor = app._editor
    (turn,) = editor.turns
    assert (turn.actor, turn.run) == ("agent", runner.run_id)
    assert len(editor._tile_items) == 3
    assert {editor.node_origin(i["instance_id"]) for i in editor._tile_items} == {turn.id}


def _pinned_palette(monkeypatch):
    from panel_flowdash.agent.live import LiveDashboardOps
    from panel_flowdash.agent.tools import FlowDashDeps

    store = MemoryAssetStore()
    first = store.create_asset("alice", "First")
    second = store.create_asset("alice", "Second")
    app = _app(store, monkeypatch)
    app._load_dashboard_sync(first.asset_id, edit=True)
    deps = FlowDashDeps(LiveDashboardOps(app))
    deps.start_request()
    return app, deps, second.asset_id


async def test_a_command_waiting_to_edit_keeps_to_the_pinned_dashboard(monkeypatch):
    app, deps, second = _pinned_palette(monkeypatch)
    registry = palette_actions(app, deps=deps)

    async def wait_to_edit(run_id=None):
        # The user opens another dashboard while another request's edits hold this one.
        app._load_dashboard_sync(second, edit=True)

    monkeypatch.setattr(deps, "wait_to_edit", wait_to_edit)
    output = await registry.invoke("run_command", {"command": "component:T/number"})
    assert output.startswith("Refused:") and "switched to another dashboard" in output
    assert app._editor._tile_items == []


async def test_a_command_the_user_may_not_run_is_refused_as_a_tool_is(monkeypatch):
    app, deps, _ = _pinned_palette(monkeypatch)
    registry = palette_actions(app, deps=deps)
    flushed = []
    monkeypatch.setattr(app._editor.edit_history, "flush", lambda: flushed.append(1))

    def refuse(command):
        raise PermissionError("Only editors may add components.")

    monkeypatch.setattr(app._command_palette, "run", refuse)
    output = await registry.invoke("run_command", {"command": "component:T/number"})
    assert output == "Refused: Only editors may add components."
    assert flushed
