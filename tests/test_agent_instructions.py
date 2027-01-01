"""The agent's instructions are composed from what each run is offered, and name no tool it is not."""

import os
import re
from pathlib import Path

import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import DashboardOps, FlowDashDeps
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
from panel_flowdash.editor import FlowDash
from tests._helpers.agent import _app
from tests._helpers.agent_report_session import REPORT_COMPONENTS, _open, _seeing

NAMES = [func.__name__ for func in TOOLS] + ["list_commands", "run_command"]
# Tool names that are also English words, e.g. "connect the output itself", are left out.
NAMED = [name for name in NAMES if "_" in name]


def _mentioned(text: str) -> set[str]:
    return {name for name in NAMED if re.search(rf"\b{name}\b", text)}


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


def _bare(monkeypatch, agent):
    """A run outside a session, on the built-in catalogue, which the session tests leave out."""
    editor = FlowDash(include_builtin_components=True)
    editor.surface = "report"

    class Runner:
        async def run(self, prompt):
            try:
                await agent.run(prompt, deps=FlowDashDeps(DashboardOps(editor)))
            finally:
                editor.dispose()

    return Runner()


def _no_palette(monkeypatch, agent):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Notes", kind=DASHBOARD_KIND)
    app = _app(store, monkeypatch, components=REPORT_COMPONENTS, agent=agent, agent_palette=False)
    app._load_dashboard_sync(model.asset_id)
    return app._agent_session.runner


def _overridden(runner):
    """*runner*, run with toolsets of the caller's that replace its own, here none."""

    class Runner:
        async def run(self, prompt):
            await runner.run(prompt, toolsets=[])

    return Runner()


def _agent(**params):
    return lambda seen: create_agent(_seeing(seen), catalogue="none", **params)


def _explore(**params):
    return lambda seen: create_explore_agent(_seeing(seen), catalogue="none", **params)


# Each run's prepared tool names and instructions: per profile, with nothing open, on a
# standalone report, with and without the command palette, and with subsets of the tools.
SCENARIOS = {
    "dashboard_edit": (_dashboard, _agent()),
    "dashboard_edit_on_its_report": (
        lambda mp, agent: _dashboard(mp, agent, surface="report"),
        _agent(),
    ),
    "dashboard_edit_without_palette": (_no_palette, _agent()),
    "dashboard_edit_with_toolsets_overridden": (
        lambda mp, agent: _overridden(_dashboard(mp, agent)),
        _agent(tools=[]),
    ),
    "report_edit": (_report, _agent()),
    "report_insert": (_inserting, _agent()),
    "explore": (_exploring, _agent()),
    "chat": (lambda mp, agent: _exploring(mp, agent, CHAT_KIND), _agent()),
    "nothing_open": (_nothing_open, _agent()),
    "nothing_open_without_dashboards": (
        lambda mp, agent: _nothing_open(mp, agent, kinds=[REPORT_KIND]),
        _agent(),
    ),
    "outside_a_session": (_bare, _agent()),
    "outside_a_session_without_tools": (_bare, _agent(tools=[])),
    "layout_tools": (_report, _agent(tools=LAYOUT_TOOLS)),
    "layout_tools_own": (_report, _agent(tools=LAYOUT_TOOLS, default_instructions=False)),
    "a_writer_alone": (_report, _agent(tools=["edit_report"], default_instructions=False)),
    "a_writer_while_inserting": (
        _inserting,
        _agent(tools=["get_dashboard", "set_report", "run_pending"], default_instructions=False),
    ),
    "replacing_yaml": (
        _dashboard,
        _agent(tools=["get_dashboard", "replace_dashboard"], default_instructions=False),
    ),
    "explore_agent": (_exploring, _explore()),
    "explore_agent_in_a_chat": (lambda mp, agent: _exploring(mp, agent, CHAT_KIND), _explore()),
    "explore_agent_reading": (_exploring, _explore(tools=["get_dashboard"])),
    "explore_agent_without_tools": (_exploring, _explore(tools=[])),
}

SNAPSHOT = Path(__file__).parent / "snapshots" / "agent_instructions.txt"
UPDATE = os.environ.get("FLOWDASH_UPDATE_SNAPSHOTS") == "1"


def _sections(instructions: str) -> list[str]:
    """Split *instructions* into its paragraphs and bullets, each with its own lines."""
    sections: list[str] = []
    blank = True
    for line in instructions.splitlines():
        if not line.strip():
            blank = True
            continue
        if blank or line.startswith("- "):
            sections.append(line)
        else:
            sections[-1] += "\n" + line
        blank = False
    return sections


def _key(section: str) -> str:
    words = re.findall(r"[A-Za-z0-9_/]+", section)[:6]
    return "-".join(words).lower() or "empty"


def _read_snapshot() -> tuple[dict[str, str], dict[str, tuple[list[str], list[str]]]]:
    """The shared sections by key, and each scenario's tool names and section keys, in order."""
    sections: dict[str, list[str]] = {}
    scenarios: dict[str, list[str]] = {}
    current = None
    for line in SNAPSHOT.read_text().splitlines() if SNAPSHOT.exists() else ():
        if line.startswith("## section "):
            current = sections.setdefault(line[len("## section ") :], [])
        elif line.startswith("## scenario "):
            current = scenarios.setdefault(line[len("## scenario ") :], [])
        elif current is not None:
            current.append(line)
    texts = {key: "\n".join(lines).strip("\n") for key, lines in sections.items()}
    parsed = {}
    for name, lines in scenarios.items():
        tools = lines[0].removeprefix("tools:").split()
        parsed[name] = (tools, [line for line in lines[1:] if line])
    return texts, parsed


def _write_snapshot(results: dict[str, tuple[list[str], list[str]]]) -> None:
    keys: dict[str, str] = {}
    taken: set[str] = set()
    for _, sections in results.values():
        for section in sections:
            if section in keys:
                continue
            key, n = _key(section), 1
            while key in taken:
                n += 1
                key = f"{_key(section)}-{n}"
            keys[section] = key
            taken.add(key)
    out = [
        "# The tool names and instructions each scenario of tests/test_agent_instructions.py",
        "# prepares, the instructions split into sections shared between scenarios. Regenerate",
        "# with FLOWDASH_UPDATE_SNAPSHOTS=1 and review the diff.",
        "",
    ]
    for name, (tools, sections) in results.items():
        out += [f"## scenario {name}", f"tools: {' '.join(tools)}".rstrip()]
        out += [keys[section] for section in sections]
        out.append("")
    for section, key in keys.items():
        out += [f"## section {key}", section, ""]
    SNAPSHOT.parent.mkdir(exist_ok=True)
    SNAPSHOT.write_text("\n".join(out))


# Each scenario is prepared once per process: the snapshot and the tool-name
# checks below read the same result.
_PREPARED: dict[str, tuple[list[str], list[str]]] = {}


async def _prepared(monkeypatch, scenario):
    if scenario not in _PREPARED:
        setup, make = SCENARIOS[scenario]
        seen = {}
        with monkeypatch.context() as patched:
            runner = setup(patched, make(seen))
            await runner.run("Hi")
        _PREPARED[scenario] = sorted(seen["tools"]), _sections(seen["instructions"])
    return _PREPARED[scenario]


async def test_the_snapshot_has_every_scenario_in_order(monkeypatch):
    if UPDATE:
        _write_snapshot(
            {scenario: await _prepared(monkeypatch, scenario) for scenario in SCENARIOS}
        )
    _, expected = _read_snapshot()
    assert list(expected) == list(SCENARIOS)


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_prepared_tools_and_instructions_match_the_snapshot(monkeypatch, scenario):
    tools, sections = await _prepared(monkeypatch, scenario)
    texts, expected = _read_snapshot()
    assert tools == expected[scenario][0]
    assert sections == [texts[key] for key in expected[scenario][1]]


@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_prepared_instructions_name_only_tools_the_run_has(monkeypatch, scenario):
    tools, sections = await _prepared(monkeypatch, scenario)
    assert _mentioned("\n".join(sections)) <= set(tools)


def test_the_palette_is_mentioned_only_while_the_session_offers_it():
    _, expected = _read_snapshot()
    for scenario, offered in [
        ("dashboard_edit", True),
        ("dashboard_edit_without_palette", False),
        ("dashboard_edit_with_toolsets_overridden", False),
        ("outside_a_session", False),
        ("outside_a_session_without_tools", False),
    ]:
        tools, keys = expected[scenario]
        assert ("run_command" in tools) is offered, scenario
        assert any(key.startswith("list_commands") for key in keys) is offered, scenario


def test_the_explore_agent_is_told_only_of_the_tools_it_is_offered():
    _, expected = _read_snapshot()
    tools, reading = expected["explore_agent_reading"]
    assert tools == ["get_dashboard"]
    assert any(key.startswith("start-with-get_dashboard") for key in reading)
    _, without = expected["explore_agent_without_tools"]
    for keys in (reading, without):
        # The read-only and provenance rules stay; the rules of the tools it lacks go.
        assert any(key.startswith("answer-questions") for key in keys)
        assert any(key.startswith("your-nodes-are-built") for key in keys)
        assert not any(key.startswith(("add-the-nodes", "run-preview_dashboard")) for key in keys)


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
