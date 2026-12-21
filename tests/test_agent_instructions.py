"""The agent's instructions are composed from what each run is offered, and name no tool it is not."""

import re

import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.assistant import (
    _FRAGMENTS,
    EXPLORE_INSTRUCTIONS,
    INSTRUCTIONS,
    Offer,
    compose_instructions,
    create_agent,
    create_explore_agent,
    instruction_fragments,
)
from panel_flowdash.agent.ops import ReportInsertion
from panel_flowdash.agent.tools import LAYOUT_TOOLS, TOOLS
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from tests._helpers.agent import _app
from tests._helpers.agent_report_session import REPORT_COMPONENTS, _open, _seeing

NAMES = [func.__name__ for func in TOOLS] + ["list_commands", "run_command"]
# Tool names that are also English words, e.g. "connect the output itself", are left out.
NAMED = [name for name in NAMES if "_" in name]

BUILD = ["build", "together", "names"]
CHECK = ["ports", "preview", "selections"]
GRAPH = [*BUILD, *CHECK]
SAFE = ["saving", "rights", "untrusted"]
SAFE_COMMANDS = ["saving", "commands", "rights", "untrusted"]


def _mentioned(text: str) -> set[str]:
    return {name for name in NAMED if re.search(rf"\b{name}\b", text)}


def _fragments(instructions: str) -> list[str]:
    """The fragments the prepared instructions say, in order."""
    found = []
    for fragment in _FRAGMENTS:
        text = fragment.text
        if fragment.name == "handover":
            text = text.split("{target}")[0]
        if text.strip() in instructions:
            found.append(fragment.name)
    return found


def _report(monkeypatch, agent):
    return _open(monkeypatch, REPORT_KIND, agent=agent)[2].runner


def _inserting(monkeypatch, agent):
    session = _open(monkeypatch, REPORT_KIND, agent=agent)[2]
    session.ops.report_insert = ReportInsertion(index=0)
    return session.runner


def _dashboard(monkeypatch, agent, surface=None):
    _, app, session = _open(monkeypatch, DASHBOARD_KIND, agent=agent)
    if surface:
        app._editor.surface = surface
    return session.runner


def _nothing_open(monkeypatch, agent, kinds=None):
    app = _app(MemoryAssetStore(), monkeypatch, components=REPORT_COMPONENTS, agent=agent)
    if kinds is not None:
        app._use_asset_kinds(frozenset(kinds))
    return app._agent_session.runner


def _exploring(monkeypatch, agent, kind=DASHBOARD_KIND):
    _, _, session = _open(monkeypatch, kind, agent=create_agent(_seeing({})), explore_agent=agent)
    return session.explore_runner


# The fragments each run's prepared instructions say: per profile, with nothing open,
# on a standalone report, and with subsets of the tools.
SCENARIOS = {
    "dashboard_edit": (
        _dashboard,
        {},
        [
            *("format", "start", "lookup", *BUILD, "parameters", "groups", *CHECK, "tiles"),
            *("arrange_canvas", "arrange_tiles", "yaml", "handover", "title", "filters"),
            *SAFE_COMMANDS,
            "revision",
        ],
    ),
    "dashboard_edit_on_its_report": (
        lambda mp, agent: _dashboard(mp, agent, surface="report"),
        {},
        [
            *("format", "start", "lookup", *BUILD, "parameters", "groups", *CHECK, "tiles"),
            *("arrange_canvas", "arrange_tiles", "yaml", "handover", "title", "filters"),
            *("report", "report_data", "ask", "run_pending", *SAFE_COMMANDS, "revision"),
        ],
    ),
    "report_edit": (
        _report,
        {},
        [
            *("format", "start", "lookup", *BUILD, "parameters", "groups", *CHECK),
            *("arrange_canvas", "handover", "title", "report", "report_data", "ask"),
            *("run_pending", *SAFE_COMMANDS),
        ],
    ),
    "report_insert": (
        _inserting,
        {},
        ["format", "start", "lookup", *BUILD, "groups", *CHECK, "report", "report_data", *SAFE],
    ),
    "explore": (_exploring, {}, ["format", "start", "lookup", *GRAPH, *SAFE]),
    "chat": (
        lambda mp, agent: _exploring(mp, agent, CHAT_KIND),
        {},
        ["format", "start", "lookup", *GRAPH, *SAFE],
    ),
    "nothing_open": (
        _nothing_open,
        {},
        [
            *("format", "start", "open_or_new", "lookup", "new_dashboard", "templates"),
            *(*BUILD, "parameters", "groups", *CHECK, "tiles", "arrange_canvas"),
            *("arrange_tiles", "yaml", "title", "filters", *SAFE_COMMANDS, "revision"),
        ],
    ),
    "nothing_open_without_dashboards": (
        lambda mp, agent: _nothing_open(mp, agent, kinds=[REPORT_KIND]),
        {},
        [
            *("format", "start", "lookup", *BUILD, "parameters", "groups", *CHECK, "tiles"),
            *("arrange_canvas", "arrange_tiles", "yaml", "title", "filters", *SAFE_COMMANDS),
            "revision",
        ],
    ),
    "layout_tools": (
        _report,
        {"tools": LAYOUT_TOOLS},
        [
            *("format", "handover", "title", "report", "report_data", "ask", "run_pending"),
            *SAFE_COMMANDS,
        ],
    ),
    "layout_tools_own": (
        _report,
        {"tools": LAYOUT_TOOLS, "default_instructions": False},
        ["handover", "title", "report", "report_data", "ask", "run_pending", *SAFE],
    ),
    "a_writer_alone": (
        _report,
        {"tools": ["edit_report"], "default_instructions": False},
        ["report", *SAFE],
    ),
    "a_writer_while_inserting": (
        _inserting,
        {"tools": ["get_dashboard", "set_report", "run_pending"], "default_instructions": False},
        SAFE,
    ),
    "replacing_yaml": (
        _dashboard,
        {"tools": ["get_dashboard", "replace_dashboard"], "default_instructions": False},
        [*SAFE, "revision"],
    ),
}


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_prepared_instructions_follow_what_the_run_is_offered(monkeypatch, scenario):
    setup, params, expected = SCENARIOS[scenario]
    seen = {}
    runner = setup(monkeypatch, create_agent(_seeing(seen), catalogue="none", **params))
    await runner.run("Hi")
    instructions = seen["instructions"]
    assert _fragments(instructions) == expected
    assert _mentioned(instructions) <= seen["tools"]


async def test_the_explore_agent_names_only_its_tools(monkeypatch):
    seen = {}
    runner = _exploring(monkeypatch, create_explore_agent(_seeing(seen), catalogue="none"))
    await runner.run("How many?")
    assert _mentioned(seen["instructions"]) <= seen["tools"]
    assert EXPLORE_INSTRUCTIONS.strip() in seen["instructions"]


def test_every_fragment_names_only_tools_its_condition_requires():
    # A fragment said whenever its condition holds may name no other tool.
    for fragment in _FRAGMENTS:
        for name in _mentioned(fragment.text):
            if name in ("list_commands", "run_command"):
                assert not fragment.when(Offer(frozenset(NAMES))), fragment.name
                continue
            without = Offer(
                frozenset(n for n in NAMES if n != name),
                palette=True,
                handover="report",
                components=frozenset({"Views/DeckGL", "Data/EmbedAndProject"}),
            )
            assert not fragment.when(without), (fragment.name, name)


def test_examples_name_no_component_that_does_not_exist():
    # Views/kpi and Views/map, which no catalogue has, were the examples once.
    assert not re.search(r"Views/(kpi|map)", INSTRUCTIONS + EXPLORE_INSTRUCTIONS)
    for func in TOOLS:
        assert not re.search(r"Views/(kpi|map)", func.__doc__ or ""), func.__name__


def test_named_components_are_mentioned_only_while_placeable():
    tools = frozenset(NAMES)
    assert "points" not in instruction_fragments(Offer(tools))
    assert "embeddings" not in instruction_fragments(Offer(tools))
    deckgl = Offer(tools, components=frozenset({"Views/DeckGL"}))
    assert "points" in instruction_fragments(deckgl)
    assert "embeddings" not in instruction_fragments(deckgl)


def test_instructions_are_composed_once_without_text_subtracted():
    offer = Offer(frozenset({"get_dashboard", "add_node", "connect", "set_config"}))
    text = compose_instructions(offer)
    assert "new_dashboard" not in text and "open_dashboard" not in text
    assert "Start with get_dashboard to see the open graph." in " ".join(text.split())
    # The editing and the Explore agents share one statement of linked selections.
    shared = "FlowDash highlights rows matching every brush on all linked charts"
    assert shared in " ".join(text.split())
    assert shared in " ".join(EXPLORE_INSTRUCTIONS.split())
