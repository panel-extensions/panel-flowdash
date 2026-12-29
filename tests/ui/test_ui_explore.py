"""UI tests of the Explore feed: docked by Ask beside the dashboard, full page on a phone."""

import re

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import AssetItem, FlowDash
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.agent.highlight import TILE_CLASSES
from panel_flowdash.turns import AssetTurn, agent_edits
from panel_flowdash.ui import tile_layout
from tests._helpers.agent import scripted
from tests._helpers.ui.chat import _note_agent
from tests._helpers.ui.selection import CHART, FRAME, ROWS, SelectionChart, SelectionRows, _drag
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import (
    AGENT_RUN_TIMEOUT,
    DASHBOARD_LOAD_TIMEOUT,
    ask_button,
    ask_from_palette,
    center,
    in_session,
    serve_component,
    stable_box,
)

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]

QUESTION = "Ask a question about this dashboard…"


def _open_ask(page):
    """Dock the Explore feed beside the dashboard with the bar's Ask, unless it is."""
    ask = ask_button(page)
    expect(ask).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    if ask.get_attribute("aria-pressed") != "true":
        ask.click()
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def _ask(page, apps, text="Add another note"):
    _open_ask(page)
    composer = page.get_by_placeholder(QUESTION)
    composer.fill(text)
    composer.press("Enter")
    return composer


def test_a_question_asked_in_ask_shows_its_answer_and_output(page):
    store, (dash,) = _store_with("Plant")
    agent = _note_agent()
    apps, errors = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, explore_agent=agent)
    page.get_by_text("note tile").first.wait_for()

    _open_ask(page)
    # The outputs the dashboard was made with wait, collapsed, above the questions asked here.
    expect(page.get_by_placeholder(QUESTION)).to_be_visible()
    expect(page.locator(".artifact-cell")).to_have_count(1)
    # The dashboard stays beside the feed, and its tile's view stays on it: a view is
    # on screen only once, so the feed's card says where it is.
    expect(page.get_by_text("note tile")).to_have_count(1)
    # Outputs saved without a request read as part of the dashboard, not as lost requests.
    expect(page.get_by_text("1 output it came with", exact=False)).to_be_visible()
    page.get_by_role("button", name="Show earlier requests and edits").click()
    page.locator(".explore-earlier-toggle").first.click()
    cell = page.locator(".artifact-cell").first
    expect(cell.get_by_text("Shown on the dashboard.")).to_be_visible()
    expect(cell.get_by_text("note tile")).to_have_count(0)
    # Idle, the composer offers Send, not Stop.
    expect(page.get_by_role("button", name="Stop")).to_have_count(0)

    composer = _ask(page, apps)
    page.get_by_text("Add another note").first.wait_for()
    card = page.locator(".answer-card").last
    expect(card).to_be_visible(timeout=20000)
    # The answer is on no dashboard, so its card shows its view.
    expect(card.get_by_text("note tile")).to_be_visible()
    # The answer stays off the dashboard until it is added.
    expect(card.get_by_role("button", name="Add to this dashboard")).to_be_visible()
    explore = page.locator(".flowdash-explore")
    explore.get_by_text(re.compile(r"Done: Added node 'memo'\.")).wait_for(timeout=20000)
    expect(page.get_by_role("button", name="Stop")).to_have_count(0)
    editor = apps[0]._editor
    assert editor.ask_docked and not editor.dirty
    assert [i["instance_id"] for i in editor._tile_items] == ["n1"]
    assert not apps[0]._agent_session.drawer.open

    # The composer sits below the feed, never over its last row.
    last = card.bounding_box()
    assert last["y"] + last["height"] <= composer.bounding_box()["y"]

    # With Ask closed, only the dashboard's own tile is there.
    ask_button(page).click()
    expect(page.locator(".artifact-cell")).to_have_count(0)
    expect(page.get_by_text("note tile")).to_have_count(1, timeout=20000)
    assert errors == []


def test_add_to_dashboard_puts_an_answer_on_the_dashboard(page):
    store, (dash,) = _store_with("Plant")
    # A note like the answer's would be reused rather than added again.
    model = store._load_any(dash)
    model.items = []
    store.save_asset(model)
    agent = _note_agent()
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, explore_agent=agent)
    _ask(page, apps)
    feed = apps[0]._editor.explore_feed
    wait_until(
        lambda: (
            feed.runner is not None
            and bool(feed.runner.state.runs)
            and not feed.runner.state.running
        ),
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    card = page.locator(".answer-card").last
    button = card.get_by_role("button", name="Add to this dashboard")
    expect(button).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    button.click()
    # Adding opens edit mode on the Layout tab with the new tile marked, and hands it
    # to the assistant, whose drawer is Ask there.
    tile = page.locator(f".{TILE_CLASSES['add']}")
    expect(tile).to_have_count(1, timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(tile.get_by_text("note tile")).to_be_visible()
    editor = apps[0]._editor
    session = apps[0]._agent_session
    assert editor.editable and editor.mode == "dashboard"
    memo = next(i for i in editor._tile_items if i["instance_id"] == "memo")
    assert memo in tile_layout.grid_tiles(editor)
    expect(page.locator(".flowdash-explore")).to_have_count(0)
    expect(ask_button(page)).to_have_attribute("aria-pressed", "true")
    expect(
        page.locator(".pa-ns-row:visible", has_text="Added memo to the dashboard")
    ).to_be_visible()
    assert editor.ask and session.drawer.open

    # Done brings Ask back beside the dashboard, where the card says where the answer went.
    page.get_by_role("button", name="Done").first.click()
    page.get_by_role("button", name="Save and leave").click()
    page.locator("header.MuiAppBar-root").get_by_role("button", name="Edit", exact=True).wait_for()
    expect(ask_button(page)).to_have_attribute("aria-pressed", "true")
    placed = card.locator(".pa-answer-card-status")
    expect(placed).to_contain_text("On this dashboard", timeout=DASHBOARD_LOAD_TIMEOUT)
    assert editor.ask_docked and not session.drawer.open
    # A click on it marks the answer's tile on the dashboard beside the feed, which stays.
    placed.click()
    tile = page.locator(f".{TILE_CLASSES['add']}")
    expect(tile).to_have_count(1, timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(tile.get_by_text("note tile")).to_be_visible()
    expect(page.locator(".flowdash-explore")).to_be_visible()


def test_an_approval_waiting_in_the_drawer_shows_a_notice_while_exploring(page):
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("save_dashboard", {})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent)
    page.get_by_text("note tile").first.wait_for()
    ask_from_palette(page, "Save it")
    session = apps[0]._agent_session
    wait_until(lambda: bool(session.runner.state.pending_approvals), page, timeout=20000)
    _open_ask(page)
    wait_until(lambda: not session.drawer.open, page, timeout=10000)
    # The drawer's request is not the Explore view's: its approval stays out of the feed.
    explore = page.locator(".flowdash-explore")
    expect(explore.get_by_text("Save it")).to_have_count(0)
    expect(explore.get_by_role("button", name=re.compile("^Approve"))).to_have_count(0)
    # A notice says the approval waits, and its Review button goes back to the drawer.
    # On the docked feed's composer, the one on screen.
    notice = page.locator(".pa-ns-row:visible", has_text="Ask is waiting for your approval")
    expect(notice).to_be_visible()
    composer = page.get_by_placeholder("Ask a question about this dashboard…")
    assert (
        notice.bounding_box()["y"] + notice.bounding_box()["height"]
        <= composer.bounding_box()["y"]
    )
    notice.get_by_role("button", name="Review").click()
    wait_until(
        lambda: session.drawer.open and "approval" not in session.drawer.notices,
        page,
        timeout=10000,
    )
    expect(page.locator(".flowdash-explore")).to_have_count(0)


def answering(text):
    async def stream(messages, info):
        yield text

    return FunctionModel(stream_function=stream, model_name="answering")


def test_each_question_shows_only_where_it_was_asked(page):
    store, (dash,) = _store_with("Plant")
    drawer = Agent(
        answering("Drawer answer."), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]
    )
    explorer = Agent(
        answering("Explore answer."), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]
    )
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=drawer, explore_agent=explorer)
    page.get_by_text("note tile").first.wait_for()

    _ask(page, apps, "Which plant is largest?")
    explore = page.locator(".flowdash-explore")
    expect(explore.get_by_text("Explore answer.")).to_be_visible(timeout=20000)
    expect(explore.get_by_text("Which plant is largest?")).to_be_visible()

    ask_button(page).click()
    expect(page.locator(".flowdash-explore")).to_have_count(0)
    ask_from_palette(page, "Make the title bold")
    session = apps[0]._agent_session
    expect(page.get_by_text("Drawer answer.")).to_be_visible(timeout=20000)
    expect(page.get_by_text("Explore answer.")).to_have_count(0)
    expect(page.get_by_text("Which plant is largest?")).to_have_count(0)

    _open_ask(page)
    expect(explore.get_by_text("Explore answer.")).to_be_visible(timeout=20000)
    expect(explore.get_by_text("Drawer answer.")).to_have_count(0)
    expect(explore.get_by_text("Make the title bold")).to_have_count(0)
    assert [
        m.content for m in session.runner.state.items if getattr(m, "role", None) == "user"
    ] == ["Make the title bold"]


def test_charts_and_selection_links_survive_moving_between_explore_and_the_grid(page):
    editor = FlowDash(
        {CHART: SelectionChart, ROWS: SelectionRows}, notifications=False, editable=False
    )
    editor.new_dashboard("Sales")
    with agent_edits(run="run-1", question="Revenue by category, filtered by a brush"):
        chart_id = editor.add_component(CHART)
        rows_id = editor.add_component(ROWS)
        filter_id = editor.add_component("Data/FilterBySelection")
        kpi_id = editor.add_component("Widgets/KPI", config={"label": "Revenue"})
    assert editor.connect(rows_id, "data", filter_id, "data") is True
    assert editor.connect(chart_id, "selection", filter_id, "selection") is True
    steps = [{"op": "column", "column": "price"}, {"op": "aggregate", "how": "sum"}]
    assert editor.connect(filter_id, "filtered", kpi_id, "value", steps) is True
    kpi = editor._component_instances[kpi_id]
    chart = editor._component_instances[chart_id]
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_viewport_size({"width": 1400, "height": 1000})
    serve_component(page, editor)
    canvas = page.locator(".vega-embed canvas, .vega-embed svg").first
    canvas.wait_for(state="visible", timeout=15000)

    # Switched back and forth before anything settles, then into Explore.
    for explore in (True, False, True, False, True):
        editor.explore = explore
    expect(page.locator(".flowdash-explore .vega-embed").first).to_be_visible(timeout=15000)
    page.wait_for_timeout(500)
    plot = page.locator(
        ".flowdash-explore .vega-embed canvas, .flowdash-explore .vega-embed svg"
    ).first.bounding_box()
    _drag(page, plot, 0.05, 0.45)
    wait_until(lambda: not chart.selection.empty, page, timeout=8000)
    selected = FRAME[FRAME.category.isin(chart.selection.predicates[0].values)]
    wait_until(lambda: kpi.value == selected.price.sum(), page, timeout=8000)
    expect(
        page.locator(".flowdash-explore").get_by_text(f"{int(selected.price.sum()):,}").first
    ).to_be_visible()

    # Back on the grid the chart re-attaches and still reports its brush.
    editor.explore = False
    expect(page.locator(".flowdash-explore")).to_have_count(0)
    canvas = page.locator(".vega-embed canvas, .vega-embed svg").first
    canvas.wait_for(state="visible", timeout=15000)
    page.wait_for_timeout(500)
    left, y = _drag(page, canvas.bounding_box(), 0.05, 0.25)
    page.mouse.click(left + 300 * 0.9, y)
    wait_until(lambda: kpi.value == FRAME.price.sum(), page, timeout=8000)
    assert errors == []


@pytest.mark.parametrize("width", [390, 640])
def test_cards_stack_within_a_narrow_window(page, width):
    store, (dash,) = _store_with("Plant")
    apps = []
    page.set_viewport_size({"width": width, "height": 900})
    _serve_app(page, store, f"/asset/{dash}", apps)
    page.get_by_text("note tile").first.wait_for()
    editor = apps[0]._editor
    with agent_edits(run="run-1", question="Two notes"):
        editor.add_component("Test/note", instance_id="a")
        editor.add_component("Test/note", instance_id="b")
    if width < 600:
        # On a phone Ask is in the overflow menu, and shows the feed in place of the dashboard.
        page.get_by_role("button", name="More actions").filter(visible=True).click()
        page.get_by_role("menuitem", name="Ask").click()
        cards = page.locator(".artifact-cell").filter(has=page.get_by_text("note tile"))
    else:
        # Docked beside the dashboard, the cards say where the notes' views are.
        _open_ask(page)
        cards = page.locator(".artifact-cell", has_text="Shown on the dashboard.")
    expect(cards).to_have_count(2)

    def stacked():
        # Under load the feed lays out the second card after both are in the DOM.
        first, second = cards.first.bounding_box(), cards.last.bounding_box()
        return (
            first is not None
            and second is not None
            and second["y"] >= first["y"] + first["height"]
            and first["x"] >= 0
            and first["x"] + first["width"] <= width
        )

    wait_until(stacked, page, timeout=10000)


def test_a_manual_edit_while_exploring_keeps_the_feed_in_place(page):
    store, (dash,) = _store_with("Plant")
    apps, errors = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_viewport_size({"width": 1400, "height": 1000})
    _serve_app(page, store, f"/asset/{dash}", apps)
    expect(ask_button(page)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    editor = apps[0]._editor

    def fill():
        # A long feed: a full page shown and older entries behind it.
        for i in range(25):
            editor.end_turn()
            with agent_edits(run=f"run-{i}", question=f"Note number {i}"):
                editor.add_component("Test/note", instance_id=f"memo{i}")
        tile_layout.update_tile(editor, "memo24", visible=False)

    in_session(page, editor, fill)
    # The browser renders the 25 new tiles first, so the dock opens after them.
    expect(page.get_by_text("26/26 up to date", exact=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    _open_ask(page)
    card = page.locator(".artifact-cell", has_text="memo24")
    button = card.get_by_role("button", name="Add to dashboard")
    expect(button).to_be_visible(timeout=90000)
    button.scroll_into_view_if_needed()
    before = stable_box(card, page, timeout=20000)["y"]
    resets = []
    editor.explore_feed.state.param.watch(
        lambda e: resets.append(e) if not e.new else None, "runs"
    )
    button.click()
    expect(card.locator(".artifact-cell-done")).to_have_text(
        re.compile("On dashboard"), timeout=DASHBOARD_LOAD_TIMEOUT
    )
    page.get_by_text("Changed the tile layout").first.wait_for(timeout=DASHBOARD_LOAD_TIMEOUT)
    after = stable_box(card, page, timeout=20000)["y"]
    assert abs(after - before) < 200, (before, after)
    assert resets == []
    assert errors == []


# The elements of the Explore feed, across the shadow roots inside it.
_FEED_COUNT = """() => {
  const find = (root) => {
    for (const el of root.querySelectorAll("*")) {
      if (el.classList.contains("flowdash-explore")) return el
      const found = el.shadowRoot && find(el.shadowRoot)
      if (found) return found
    }
    return null
  }
  const roots = [find(document)]
  let n = 0
  for (let i = 0; i < roots.length; i++) {
    if (roots[i].shadowRoot) roots.push(roots[i].shadowRoot)
    for (const el of roots[i].querySelectorAll("*")) {
      n++
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  return n
}"""


def test_a_long_history_shows_its_latest_page_and_loads_earlier_ones(page):
    import time

    store, (dash,) = _store_with("Plant")
    # Load a saved history rather than rebuilding the live dashboard for every turn.
    model = store.get_asset(dash)
    for i in range(60):
        turn = AssetTurn(
            f"t{i}",
            "agent",
            f"2026-11-17T20:14:{i:02}Z",
            run=f"run-{i}",
            question=f"Note number {i}",
        )
        model.turns.append(turn)
        model.add_node(AssetItem(f"memo{i}", "Test/note", origin=turn.id))
    store.save_asset(model)
    apps = []
    page.set_viewport_size({"width": 1400, "height": 1000})
    _serve_app(page, store, f"/asset/{dash}", apps)
    expect(ask_button(page)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    editor = apps[0]._editor
    assert len(editor.turns) == 60
    start = time.monotonic()
    ask_button(page).click()
    page.locator(".artifact-cell", has_text="memo59").wait_for(timeout=120000)
    switched = time.monotonic() - start
    # The feed holds one page of the history: the latest 20 requests and their cards.
    cells = page.locator(".artifact-cell")
    expect(cells).to_have_count(20)
    questions = page.get_by_text(re.compile(r"^Note number \d+$"))
    expect(questions).to_have_count(20)
    expect(page.get_by_text("Note number 39", exact=True)).to_have_count(0)
    latest = page.get_by_text("Note number 59", exact=True)
    expect(latest).to_be_in_viewport(timeout=DASHBOARD_LOAD_TIMEOUT)
    before = stable_box(latest, page)["y"]
    one_page = page.evaluate(_FEED_COUNT)
    # A loose budget for slow runners; the page held is what bounds the feed.
    assert switched < 120, switched

    # The entry on screen stays where it is while older ones go in above it.
    feed = editor.explore_feed
    page.get_by_role("button", name=re.compile(r"Show earlier requests \(41 more\)")).click()
    # The server adds the page at once; a slow browser then takes a while to draw it.
    wait_until(lambda: len(feed.state.runs) == 40, page, timeout=60000)
    expect(cells).to_have_count(40, timeout=120000)
    page.get_by_text("Note number 20", exact=True).wait_for(state="attached")
    wait_until(
        lambda: abs(latest.bounding_box()["y"] - before) < 50, page, timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(
        page.get_by_role("button", name=re.compile(r"Show earlier requests \(21 more\)"))
    ).to_be_visible()

    # A reader at the top of the feed stays at the entry they were reading.
    page.mouse.move(*center(stable_box(page.locator(".flowdash-explore"), page)))
    for _ in range(40):
        page.mouse.wheel(0, -2000)
    top = page.get_by_text("Note number 20", exact=True)
    expect(top).to_be_in_viewport(timeout=DASHBOARD_LOAD_TIMEOUT)
    before = stable_box(top, page)["y"]
    assert 0 <= before <= 1000, before
    page.get_by_role("button", name=re.compile(r"Show earlier requests \(21 more\)")).click()
    wait_until(lambda: len(feed.state.runs) == 60, page, timeout=60000)
    expect(cells).to_have_count(60, timeout=120000)
    wait_until(
        lambda: abs(top.bounding_box()["y"] - before) < 50, page, timeout=DASHBOARD_LOAD_TIMEOUT
    )

    # The feed's elements grow with the entries shown, not with the history: the first
    # page of three is about a third of them (7.7k of 23k in Chromium), so under half
    # leaves room for what every feed holds, while a feed that held the whole history
    # from the start would already have all of them.
    expect(questions).to_have_count(60)
    whole = page.evaluate(_FEED_COUNT)
    assert one_page < whole / 2, (one_page, whole)


# The Ask dock's box, its accessible name and role, its separator's ARIA values,
# and how far the page reaches right of the window, across shadow roots.
_DOCK_STATE = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const all = (sel) => roots.flatMap((r) => [...r.querySelectorAll(sel)])
  const dock = all(".fd-ask-dock")[0]
  const bar = all("[role=separator]").find((el) => el.getAttribute("aria-label") === "Resize Ask in Explore")
  const tiles = all(".flowdash-tile").filter((el) => el.getBoundingClientRect().width > 0)
  return {
    width: dock.getBoundingClientRect().width,
    role: dock.getAttribute("role"),
    label: dock.getAttribute("aria-label"),
    now: Number(bar.getAttribute("aria-valuenow")),
    max: Number(bar.getAttribute("aria-valuemax")),
    right: Math.max(document.documentElement.scrollWidth, ...tiles.map((t) => t.getBoundingClientRect().right)),
  }
}"""


def test_the_dock_keeps_to_half_the_window_as_it_narrows(page):
    page.set_viewport_size({"width": 1024, "height": 768})
    store, (dash,) = _store_with("Plant")
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(page, store, f"/asset/{dash}", [], agent=agent, explore_agent=agent)
    page.get_by_text("note tile").first.wait_for()
    _open_ask(page)
    # A region named Ask, whose separator says its width from the start.
    wait_until(lambda: page.evaluate(_DOCK_STATE)["now"] == 480, page, timeout=8000)
    state = page.evaluate(_DOCK_STATE)
    assert (state["role"], state["label"], state["max"]) == ("region", "Ask", 512)
    handle = page.get_by_role("separator", name="Resize Ask in Explore")
    handle.focus()
    handle.press("ArrowRight")
    wait_until(lambda: page.evaluate(_DOCK_STATE)["width"] == 504, page, timeout=8000)

    page.set_viewport_size({"width": 700, "height": 768})

    def narrowed():
        # The separator describes the dock once the browser has measured it again.
        state = page.evaluate(_DOCK_STATE)
        return (state["width"], state["now"], state["max"]) == (350, 350, 350)

    wait_until(narrowed, page, timeout=8000)
    assert page.evaluate(_DOCK_STATE)["right"] <= 700
    # Wide again, it takes the width it was dragged to.
    page.set_viewport_size({"width": 1024, "height": 768})
    wait_until(lambda: page.evaluate(_DOCK_STATE)["width"] == 504, page, timeout=8000)


def test_done_is_in_reach_beside_the_assistant_in_a_narrow_window(page):
    page.set_viewport_size({"width": 1024, "height": 768})
    store, (dash,) = _store_with("Plant")
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, explore_agent=agent)
    page.get_by_text("note tile").first.wait_for()
    editor, session = apps[0]._editor, apps[0]._agent_session
    _open_ask(page)
    page.mouse.move(0, 400)
    page.locator("header.MuiAppBar-root").get_by_role("button", name="Edit", exact=True).click()
    done = page.get_by_role("button", name="Done", exact=True)
    expect(done).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    # Ask carries into edit mode as the assistant's drawer, beside the editor, not over it.
    wait_until(lambda: session.drawer.open, page, timeout=8000)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    expect(chat).to_be_visible(timeout=8000)
    expect(page.locator(".MuiBackdrop-root").filter(visible=True)).to_have_count(0)
    chat.press("Escape")
    done.click()
    wait_until(lambda: not editor.editable, page, timeout=8000)
    # View mode gets its Ask back, the feed docked beside the dashboard.
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    assert editor.ask_docked and not session.drawer.open


def test_the_assistant_opened_in_edit_mode_leaves_the_dock_closed_after(page):
    store, (dash,) = _store_with("Plant")
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, explore_agent=agent)
    page.get_by_text("note tile").first.wait_for()
    editor, session = apps[0]._editor, apps[0]._agent_session
    page.locator("header.MuiAppBar-root").get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_role("button", name="Done", exact=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    ask_button(page).click()
    wait_until(lambda: session.drawer.open, page, timeout=8000)
    page.get_by_role("button", name="Done", exact=True).click()
    wait_until(lambda: not editor.editable, page, timeout=8000)
    wait_until(lambda: not session.drawer.open, page, timeout=8000)
    expect(page.locator(".flowdash-explore")).to_have_count(0)
    expect(ask_button(page)).to_have_attribute("aria-pressed", "false")


def test_the_assistant_keeps_to_half_the_window_as_it_narrows(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    store, (dash,) = _store_with("Plant")
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    apps = []
    _serve_app(page, store, f"/asset/{dash}?edit=true", apps, agent=agent, explore_agent=agent)
    session = apps[0]._agent_session
    expect(page.get_by_role("button", name="Done", exact=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    ask_button(page).click()
    wait_until(lambda: session.drawer.open, page, timeout=8000)
    # Stored as wide as dragging allows, half the window; released panel-agents has no
    # resize handle, so the width is set as a drag stores it.
    apps[0]._editor._split_view.preferences.assistant_width = 720
    wait_until(lambda: session.drawer.width == 720, page, timeout=8000)
    paper = page.locator(".MuiDrawer-paper").filter(
        has=page.get_by_placeholder(re.compile("^Ask the agent"))
    )
    for width in (1000, 700):
        page.set_viewport_size({"width": width, "height": 900})
        wait_until(lambda w=width: session.drawer.width == w // 2, page, timeout=8000)
        wait_until(
            lambda w=width: abs(paper.bounding_box()["width"] - w // 2) < 2, page, timeout=8000
        )
        assert page.evaluate("document.documentElement.scrollWidth") <= width
        page.get_by_role("button", name="Done", exact=True).click(trial=True)
    # Wide again, it takes the width it was dragged to.
    page.set_viewport_size({"width": 1440, "height": 900})
    wait_until(lambda: session.drawer.width == 720, page, timeout=8000)


def test_a_view_opened_from_the_ask_dock_overlays_the_dashboard_beside_the_dock(page):
    def configure(app, content, route):
        feed = app.editor.explore_feed
        if feed.chat_configured:
            return
        feed.configure_chat(inspector=True)

    page.set_viewport_size({"width": 1280, "height": 800})
    store, (dash,) = _store_with("Plant")
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    apps = []
    _serve_app(
        page,
        store,
        f"/asset/{dash}",
        apps,
        agent=agent,
        explore_agent=agent,
        configure_layout=configure,
    )
    page.get_by_text("note tile").first.wait_for()
    _open_ask(page)
    wait_until(lambda: page.evaluate(_DOCK_STATE)["width"] > 0, page, timeout=8000)
    feed = apps[0].editor.explore_feed
    feed.open_inspector(pn.ui.Markdown("Page one of the source"), title="Source 1 of 2")

    dialog = page.get_by_role("dialog", name="Source 1 of 2")
    expect(dialog).to_have_attribute("data-placement", "overlay")
    expect(dialog.get_by_text("Page one of the source")).to_be_visible()
    dock = page.locator(".fd-ask-dock").first
    wait_until(
        lambda: (
            abs(
                dialog.bounding_box()["x"]
                - (dock.bounding_box()["x"] + dock.bounding_box()["width"])
            )
            <= 1
        ),
        page,
        timeout=8000,
    )
    assert dialog.bounding_box()["width"] == 460
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    wait_until(lambda: not feed.inspector.opened, page)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_view_opened_from_ask_on_a_phone_is_a_full_screen_sheet(page, scheme):
    def configure(app, content, route):
        feed = app.editor.explore_feed
        if feed.chat_configured:
            return
        feed.configure_chat(inspector=True)

    page.set_viewport_size({"width": 390, "height": 800})
    store, (dash,) = _store_with("Plant")
    apps = []
    _serve_app(
        page,
        store,
        f"/asset/{dash}",
        apps,
        configure_layout=configure,
        page_options={"dark_theme": scheme == "dark"},
    )
    page.get_by_text("note tile").first.wait_for()
    page.get_by_role("button", name="More actions").filter(visible=True).click()
    page.get_by_role("menuitem", name="Ask", exact=True).click()
    messages = page.get_by_role("log", name="Chat messages")
    expect(messages).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    feed = apps[0].editor.explore_feed
    wait_until(lambda: feed.shown and not feed.docked, page)

    in_session(
        page,
        apps[0].editor,
        lambda: feed.open_inspector(pn.ui.Markdown("Page one of the source"), title="Source"),
    )
    dialog = page.get_by_role("dialog", name="Source")
    expect(dialog).to_have_attribute("data-placement", "sheet")
    expect(dialog.get_by_text("Page one of the source")).to_be_visible()
    wait_until(lambda: dialog.bounding_box()["width"] == 390, page)
    wait_until(lambda: dialog.bounding_box()["height"] == 800, page)
    back = dialog.get_by_role("button", name="Close inspector")
    wait_until(lambda: back.bounding_box()["x"] < 60, page)

    back.click()
    expect(dialog).to_be_hidden()
    wait_until(lambda: not feed.inspector.opened, page)
    expect(messages).to_be_visible()
