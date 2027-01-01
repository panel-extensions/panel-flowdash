"""UI tests of find in a chat and the turn rail, on the chat page, in Ask's drawer and on a phone."""

import re

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash
from panel_flowdash.explore import ExploreFeed
from panel_flowdash.turns import agent_edits
from panel_flowdash.views.vegalite import VEGALITE_ID, VegaLite
from tests._helpers.ui.answer_card import _chat

from ..answer_components import COMPONENTS, TABLE_CALLS, TABLE_VIEW_CALLS, by_question
from .test_ui_chat_page import _assert_edges_match, _attachments, _composer_box
from .util import (
    AGENT_RUN_TIMEOUT,
    DASHBOARD_LOAD_TIMEOUT,
    SHADOW_ALL,
    HeldSocket,
    _shot,
    ask_button,
    wait_for_page,
)

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


def _renamed(calls, suffix):
    """Return *calls* with every node they add or connect renamed, so a later turn can repeat them."""
    renamed = []
    for tool, args in calls:
        args = dict(args)
        if "name" in args:
            args["name"] += suffix
        for end in ("source", "target"):
            if end in args:
                node, port = args[end].split(".")
                args[end] = f"{node}{suffix}.{port}"
        renamed.append((tool, args))
    return tuple(renamed)


def _chart_calls(suffix, title):
    chart = {
        "spec": {
            "mark": "bar",
            "title": title,
            "encoding": {
                "x": {"field": "year_online", "type": "ordinal"},
                "y": {"field": "new_capacity_mw", "type": "quantitative"},
            },
        }
    }
    calls = (
        *TABLE_CALLS,
        ("add_node", {"component": VEGALITE_ID, "name": "capacity_chart", "config": chart}),
        ("connect", {"source": "capacity_by_year.result", "target": "capacity_chart.data"}),
    )
    return _renamed(calls, suffix)


#: Five turns: a chart, a table, a text answer, a second chart and a second text answer.
QUESTIONS = (
    "Chart the new capacity by year",
    "Show the yearly figures as a table",
    "Why did 2020 add the most?",
    "Plot it again for the turbines",
    "Anything else to note?",
)
KINDS = ["chart", "table", "text", "chart", "text"]
RUNS = {
    "Chart the": _chart_calls("", "New capacity by year online"),
    "as a table": _renamed(TABLE_VIEW_CALLS, "_t"),
    "Plot it": _chart_calls("_p", "Turbine capacity added"),
    "": (),
}


def _serve(page, store, suffix, apps, wait=True, **params):
    from .util import serve_component

    components = {**COMPONENTS, VEGALITE_ID: VegaLite}

    def factory():
        app = FlowDashApp(
            registry=normalize_components(components),
            store=store,
            notifications=False,
            include_builtin_components=False,
            agent=Agent(by_question(RUNS), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]),
            explore_agent=Agent(
                by_question(RUNS), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]
            ),
            **params,
        )
        apps.append(app)
        return app

    serve_component(page, {"/asset/[^/]+": factory, "/": factory}, suffix=suffix, wait=wait)


def _ask_all(page, apps, questions=QUESTIONS):
    """Ask *questions* one after the other, each once the previous answer is done."""
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    feed = apps[0]._editor.explore_feed
    asked = page.locator(".fd-question").count()
    for question in questions:
        before = len(feed.runner.state.runs) if feed.runner is not None else 0
        composer = explore.locator("textarea").first
        composer.fill(question)
        composer.press("Enter")
        wait_until(
            lambda before=before: (
                feed.runner is not None
                and len(feed.runner.state.runs) > before
                and not feed.runner.state.running
            ),
            page,
            timeout=AGENT_RUN_TIMEOUT,
        )
    expect(page.locator(".fd-question")).to_have_count(asked + len(questions))


def _serve_chat(page, width=1280, scheme="light"):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 800})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True,
           page_options={"dark_theme": scheme == "dark"})  # fmt: skip
    _ask_all(page, apps)


def _marks(page):
    return page.locator(".fd-chat-find .rail .mark")


def _current(page):
    return page.locator(".fd-chat-find .rail .mark.current")


def _in_view(page, locator):
    """Whether *locator*'s top sits inside the feed's view."""
    log = page.locator(".flowdash-explore .chat-feed-log").bounding_box()
    box = locator.bounding_box()
    return box is not None and log["y"] - 1 <= box["y"] < log["y"] + log["height"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_rail_marks_each_turn_by_its_answer_and_jumps_to_it(page, scheme):
    _serve_chat(page, scheme=scheme)
    rail = page.locator(".fd-chat-find .rail")
    expect(rail).to_be_visible()
    expect(_marks(page)).to_have_count(5)
    wait_until(lambda: [m.get_attribute("data-kind") for m in _marks(page).all()] == KINDS, page)
    # The latest question goes to the top of the view, so its turn is lit.
    expect(_current(page)).to_have_attribute("aria-label", f"Turn 5: {QUESTIONS[4]}")
    expect(rail.locator(".position")).to_have_text("5/5")

    # The rail keeps clear of the reading column.
    cards = page.locator(".pa-answer-card-inner")
    rail_x = rail.bounding_box()["x"]
    assert all(
        box["x"] + box["width"] <= rail_x
        for box in map(lambda c: c.bounding_box(), cards.all())
        if box
    )

    # Hovering a mark says what the turn asked and shows its chart.
    _marks(page).nth(3).hover()
    card = page.locator(".fd-chat-find .card")
    expect(card).to_be_visible()
    expect(card.locator(".card-head")).to_have_text("Turn 4 of 5 · Chart")
    expect(card.locator(".card-question")).to_have_text(QUESTIONS[3])
    expect(card.locator(".card-title")).to_have_text("Turbine capacity added")
    expect(card.locator(".card-thumb canvas, .card-thumb svg")).to_have_count(1)
    _shot(page, f"rail-hover-{scheme}")

    _marks(page).first.click()
    first = page.locator(".fd-question", has_text=QUESTIONS[0])
    wait_until(lambda: _in_view(page, first), page)
    expect(_current(page)).to_have_attribute("aria-label", f"Turn 1: {QUESTIONS[0]}")
    page.mouse.move(5, 400)
    expect(card).to_be_hidden()

    # Alt+Down steps to the next turn, with focus anywhere in the conversation.
    page.locator(".fd-chat-bar").click()
    page.keyboard.press("Alt+ArrowDown")
    second = page.locator(".fd-question", has_text=QUESTIONS[1])
    wait_until(lambda: _in_view(page, second), page)
    expect(_current(page)).to_have_attribute("aria-label", f"Turn 2: {QUESTIONS[1]}")
    page.keyboard.press("Alt+ArrowUp")
    expect(_current(page)).to_have_attribute("aria-label", f"Turn 1: {QUESTIONS[0]}")


def _assert_turns_share_the_composer_edges(page):
    """The answer card, a text answer and a question's right edge line up with the composer."""
    explore = page.locator(".flowdash-explore")
    composer = _composer_box(explore)
    bubble = explore.locator(".fd-question .MuiPaper-root").last
    card = explore.locator(".pa-answer-card").last
    text = explore.locator(".fd-turn-answer .fd-turn-markdown").last
    _assert_edges_match("question bubble", bubble.bounding_box(), composer, check_left=False)
    _assert_edges_match("answer card", card.bounding_box(), composer)
    _assert_edges_match("answer text", text.bounding_box(), composer)


@pytest.mark.parametrize("width", [1440, 1180, 900, 390])
def test_the_turns_and_the_composer_share_edges_with_and_without_the_rail(page, width):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": width, "height": 800})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    rail = page.locator(".fd-chat-find .rail")

    _ask_all(page, apps, QUESTIONS[:3])
    expect(rail).to_be_hidden()
    _assert_turns_share_the_composer_edges(page)

    _ask_all(page, apps, QUESTIONS[3:])
    if width > 400:
        expect(rail).to_be_visible()
        # The gutter is set once the rail is drawn; wait for the composer to take it too.
        wait_until(lambda: _assert_turns_share_the_composer_edges(page) is None, page)
        _shot(page, f"rail-aligned-{width}")
    else:
        expect(rail).to_be_hidden()
        _assert_turns_share_the_composer_edges(page)


def test_the_composer_keeps_the_turns_edges_when_the_width_crosses_the_gutter_breakpoint(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 880, "height": 800})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    _ask_all(page, apps, QUESTIONS)
    expect(page.locator(".fd-chat-find .rail")).to_be_visible()
    wait_until(lambda: _assert_turns_share_the_composer_edges(page) is None, page)
    for width in (1180, 880, 1180):
        page.set_viewport_size({"width": width, "height": 800})
        expect(page.locator(".fd-chat-find .rail")).to_be_visible()
        wait_until(lambda: _assert_turns_share_the_composer_edges(page) is None, page)


_HIT_PLACES = """
() => {
  const places = []
  for (const range of CSS.highlights.get("fd-find-hit") || []) {
    const parent = range.startContainer.parentElement
    places.push(parent.closest(".pa-answer-card-title") ? "title"
      : parent.closest("th, .tabulator-col-title") ? "column"
      : "message")
  }
  return places.sort()
}
"""


_CURRENT_IN_VIEW = f"""
() => {{
{SHADOW_ALL}
  const [range] = CSS.highlights.get("fd-find-current") || []
  const log = all(all(document, ".flowdash-explore")[0].shadowRoot, ".chat-feed-log")[0]
  if (!range || !log) return false
  const box = range.getBoundingClientRect()
  const view = log.getBoundingClientRect()
  return box.top >= view.top && box.bottom <= view.bottom
}}
"""


def test_find_marks_messages_titles_and_column_headers_and_steps_through_them(page):
    _serve_chat(page)
    field = page.locator(".fd-find-field input")
    expect(field).to_be_hidden()
    prevented = page.evaluate_handle(
        "() => { const seen = []; window.addEventListener('keydown', e => "
        "{ if (e.key === 'f') seen.push(e.defaultPrevented) }); return seen }"
    )

    page.locator(".fd-question", has_text=QUESTIONS[2]).click()
    page.keyboard.press("Control+f")
    expect(field).to_be_focused()
    field.press_sequentially("capacity")
    count = page.locator(".fd-chat-find .count")
    # The first question, both charts' titles, the table's title and its column; not the
    # steps or the SQL, which also name it.
    expect(count).to_have_text("1 of 5")
    assert page.evaluate(_HIT_PLACES) == ["column", "message", "title", "title", "title"]
    hits = page.locator(".fd-chat-find .rail .mark.hit")
    expect(hits).to_have_count(3)
    _shot(page, "find-light")

    field.press("Enter")
    expect(count).to_have_text("2 of 5")
    field.press("Shift+Enter")
    expect(count).to_have_text("1 of 5")
    field.press("Shift+Enter")
    expect(count).to_have_text("5 of 5")
    wait_until(lambda: page.evaluate(_CURRENT_IN_VIEW), page)
    field.press("Enter")
    expect(count).to_have_text("1 of 5")
    wait_until(lambda: page.evaluate(_CURRENT_IN_VIEW), page)
    page.locator(".fd-chat-find").get_by_role("button", name="Next match").click()
    expect(count).to_have_text("2 of 5")

    field.fill("")
    field.press_sequentially("select")
    expect(count).to_have_text("No results")

    # A second Ctrl+F with the field, or a button of the bar, focused is the browser's own find.
    field.press("Control+f")
    assert prevented.json_value() == [True, False]
    page.locator(".fd-chat-find").get_by_role("button", name="Next match").click()
    page.keyboard.press("Control+f")
    assert prevented.json_value() == [True, False, False]

    # Escape closes it from anywhere in the bar.
    page.keyboard.press("Escape")
    expect(field).to_be_hidden()
    expect(
        page.locator(".fd-chat-find").get_by_role("button", name="Find in chat (Ctrl+F)")
    ).to_be_visible()
    assert page.evaluate("() => CSS.highlights.has('fd-find-hit')") is False
    expect(hits).to_have_count(0)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_in_asks_drawer_the_rail_is_compact_and_hidden_at_360_px(page, scheme):
    store = MemoryAssetStore()
    fleet = store.create_asset(resolve_identity().user, "Fleet Overview")
    apps = []
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{fleet.asset_id}", apps,
           page_options={"dark_theme": scheme == "dark"})  # fmt: skip
    ask = ask_button(page)
    expect(ask).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    ask.click()
    header = page.locator(".explore-dock-header")
    expect(header.locator(".explore-dock-title")).to_have_text("Ask about Fleet Overview")
    _ask_all(page, apps, QUESTIONS[:4])
    rail = page.locator(".fd-chat-find .rail")
    expect(rail).to_be_visible()
    expect(rail).to_have_class("rail shown compact")
    _shot(page, f"drawer-{scheme}")

    # Ctrl+F finds in the drawer only while focus is in it.
    page.locator(".fd-question").first.click()
    page.keyboard.press("Control+f")
    field = header.locator(".fd-find-field input")
    expect(field).to_be_focused()
    expect(header.locator(".explore-dock-title")).to_be_hidden()
    expect(header.get_by_role("button", name="Close Ask")).to_be_hidden()
    field.press_sequentially("capacity")
    expect(page.locator(".fd-chat-find .count")).to_have_text("1 of 5")
    field.press("Escape")
    expect(header.locator(".explore-dock-title")).to_be_visible()

    apps[0]._editor._ask_dock.width = 480
    expect(rail).to_be_visible()
    wait_until(lambda: _assert_turns_share_the_composer_edges(page) is None, page)

    apps[0]._editor._ask_dock.width = 360
    expect(rail).to_be_hidden()
    wait_until(lambda: _assert_turns_share_the_composer_edges(page) is None, page)
    header.get_by_role("button", name="Find in chat (Ctrl+F)").click()
    expect(field).to_be_focused()
    field.press_sequentially("table")
    expect(page.locator(".fd-chat-find .count")).to_have_text("1 of 2")
    _shot(page, f"drawer-360-{scheme}")
    page.keyboard.press("Escape")
    expect(field).to_be_hidden()

    # Alt+Down steps on from the turn scrolled to, with no rail drawn.
    first = page.locator(".fd-question", has_text=QUESTIONS[0])
    second = page.locator(".fd-question", has_text=QUESTIONS[1])
    first.click()
    log = page.locator(".flowdash-explore .chat-feed-log")
    log.hover()
    for _ in range(20):
        page.mouse.wheel(0, -2000)
    wait_until(lambda: _in_view(page, first), page)
    page.keyboard.press("Alt+ArrowDown")
    wait_until(lambda: _in_view(page, second) and not _in_view(page, first), page)


@pytest.mark.parametrize("width", [390, 550])
def test_on_a_phone_find_takes_over_the_bar_and_there_is_no_rail(page, width):
    _serve_chat(page, width=width)
    page.set_viewport_size({"width": width, "height": 844})
    expect(page.get_by_role("button", name="Back to chats")).to_be_visible()
    expect(page.locator(".fd-chat-find .rail")).to_be_hidden()
    bar = page.locator(".fd-chat-bar")
    bar.get_by_role("button", name="Find in chat (Ctrl+F)").click()
    field = bar.locator(".fd-find-field input")
    expect(field).to_be_focused()
    expect(bar.locator(".fd-chat-title")).to_be_hidden()
    expect(bar.locator(".fd-chat-menu")).to_be_hidden()
    field.press_sequentially("capacity")
    expect(page.locator(".fd-chat-find .count")).to_have_text("1 of 5")
    _shot(page, f"find-phone-{width}")
    bar.get_by_role("button", name="Close find").click()
    expect(bar.locator(".fd-chat-title")).to_be_visible()


_HIT_TEXTS = """
() => [...(CSS.highlights.get("fd-find-hit") || [])].map(range => range.toString())
"""


def test_a_short_chat_steps_through_turns_without_a_rail_and_finds_across_case_folds(page):
    errors = []
    page.on("pageerror", errors.append)
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1280, "height": 420})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    questions = ("Which port is the busiest?", "What about İzmir?", "And the smallest one?")
    _ask_all(page, apps, questions)
    expect(page.locator(".fd-chat-find .rail")).to_be_hidden()

    # At the end of the feed the last turn is the one being read, so Alt+Up goes to the second.
    log = page.locator(".flowdash-explore .chat-feed-log")
    wait_until(
        lambda: log.evaluate("e => e.scrollTop + e.clientHeight >= e.scrollHeight - 2"), page
    )
    page.locator(".fd-chat-bar").click()
    page.keyboard.press("Alt+ArrowUp")
    first = page.locator(".fd-question", has_text=questions[0])
    second = page.locator(".fd-question", has_text=questions[1])
    wait_until(lambda: _in_view(page, second) and not _in_view(page, first), page)
    page.keyboard.press("Alt+ArrowUp")
    wait_until(lambda: _in_view(page, first), page)

    # Lower-casing İ makes the text longer; the hit is still on the characters searched for.
    page.keyboard.press("Control+f")
    field = page.locator(".fd-find-field input")
    expect(field).to_be_focused()
    field.press_sequentially("ZMIR")
    expect(field).to_have_value("ZMIR")
    expect(page.locator(".fd-chat-find .count")).to_contain_text("1 of")
    texts = page.evaluate(_HIT_TEXTS)
    assert texts and set(texts) == {"zmir"}

    # Jumped to the first turn and then found in the last, Alt+Up steps back from the last.
    field.fill("smallest")
    expect(page.locator(".fd-chat-find .count")).to_have_text("1 of 1")
    field.press("Escape")
    expect(field).to_be_hidden()
    page.keyboard.press("Alt+ArrowUp")
    wait_until(lambda: _in_view(page, second) and not _in_view(page, first), page)
    assert errors == []


def _seed(store, asset_id, topics):
    """Store 20 asked turns on asset *asset_id*, the i-th about ``topics.get(i)``, as a chat stores its answers."""
    seeder = FlowDash(
        components=COMPONENTS,
        notifications=False,
        include_builtin_components=False,
        user=resolve_identity().user,
    )
    seeder.new_dashboard("Seed")
    for i in range(20):
        seeder.end_turn()
        topic = topics.get(i, f"topic {i}")
        with agent_edits(run=f"explore-seed-{i}", question=f"Question {i} about {topic}"):
            seeder.add_component("Test/kpi", instance_id=f"k{i}")
    seeded = seeder.to_model()
    seeder.dispose()
    stored = store._load_any(asset_id)
    stored.replace_nodes(seeded.nodes(), seeded.all_edges())
    stored.turns = seeded.turns
    store.save_asset(stored)


#: Earlier pages in up to 16 answered turns, which the server builds and the feed renders as
#: slowly as the chat's first view, see _long_chat.
PAGE_IN_TIMEOUT = AGENT_RUN_TIMEOUT


def _long_chat(page, monkeypatch, width=1280, height=480, drawer=False, topics=None):
    """Serve a saved chat of 20 turns, the 7th about the harbour, of which the latest 8 are shown.

    Earlier pages in the 8 turns before those shown, or more to reach a match:
    the harbour brings in turns 5 to 12. With *drawer* it is the chat of a
    dashboard, in Ask's drawer at its narrowest.
    """
    topics = {6: "the harbour"} if topics is None else topics
    monkeypatch.setattr(ExploreFeed.param.page_size, "default", 8)
    store = MemoryAssetStore()
    apps = []
    page.set_viewport_size({"width": width, "height": height})
    # Building the answered turns takes seconds on a desktop and far longer on a CI
    # runner, so the first view of the chat gets as long as an agent run.
    if drawer:
        fleet = store.create_asset(resolve_identity().user, "Fleet Overview")
        _seed(store, fleet.asset_id, topics)
        _serve(page, store, f"/asset/{fleet.asset_id}", apps)
        ask = ask_button(page)
        expect(ask).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        ask.click()
    else:
        chat = _chat(store)
        _seed(store, chat.asset_id, topics)
        _serve(page, store, f"/asset/{chat.asset_id}", apps, wait=False, chats=True)
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    wait_for_page(page)
    if drawer:
        apps[0]._editor._ask_dock.width = 360
    feed = apps[0]._editor.explore_feed
    # The server pages out the 12 oldest; only then is the page checked.
    wait_until(lambda: len(feed._older) == 12, page, timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".fd-question")).to_have_count(8, timeout=DASHBOARD_LOAD_TIMEOUT)
    return apps


#: Records whether a Ctrl+F reached the page's end unhandled, i.e. left to the browser's own find.
_WATCH_CTRL_F = """
() => {
  window.__ctrlF = []
  window.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") window.__ctrlF.push(e.defaultPrevented)
  })
}
"""

#: Redraws the rail, as a scroll of the feed does, and resolves once it has.
_REDRAW = f"""
async () => {{
{SHADOW_ALL}
  const log = all(all(document, ".flowdash-explore")[0].shadowRoot, ".chat-feed-log")[0]
  log.dispatchEvent(new Event("scroll"))
  for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame)
}}
"""


def test_find_and_the_rail_reach_requests_paged_out_of_a_long_chat(page, monkeypatch):
    # Short enough that the rail's marks for 16 turns need to scroll.
    _long_chat(page, monkeypatch, height=400)
    expect(_marks(page)).to_have_count(8)
    rail = page.locator(".fd-chat-find .rail")
    # Turns are numbered in the whole chat, counting those paged out.
    expect(rail.locator(".position")).to_contain_text("/20")
    expect(_marks(page).first).to_have_attribute(
        "aria-label", "Turn 13: Question 12 about topic 12"
    )

    # Jumped to the last turn, the reader finds an earlier one.
    _marks(page).last.click()
    expect(rail.locator(".position")).to_have_text("20/20")
    page.evaluate(_WATCH_CTRL_F)
    page.locator(".fd-question").last.click()
    page.keyboard.press("Control+f")
    field = page.locator(".fd-find-field input")
    expect(field).to_be_focused()
    field.press_sequentially("harbour")
    count = page.locator(".fd-chat-find .count")
    expect(count).to_have_text("1 earlier")
    page.locator(".fd-chat-find").get_by_role("button", name="Earlier").click()
    # The page holding the match and those after it come in, and the match is current.
    expect(count).to_have_text("1 of 1", timeout=PAGE_IN_TIMEOUT)
    wait_until(lambda: page.evaluate(_CURRENT_IN_VIEW), page)
    expect(_marks(page)).to_have_count(16)
    expect(rail.locator(".position")).to_have_text("7/20")
    # Earlier goes once nothing earlier matches, and focus is back in the field.
    expect(page.locator(".fd-chat-find").get_by_role("button", name="Earlier")).to_be_hidden()
    expect(field).to_be_focused()
    page.keyboard.press("Control+f")
    assert page.evaluate("window.__ctrlF") == [True, False]
    page.keyboard.press("Escape")
    expect(field).to_be_hidden()

    # Alt+Down steps on from the turn found, not the one jumped to before.
    page.keyboard.press("Alt+ArrowDown")
    expect(rail.locator(".position")).to_have_text("8/20")
    question = page.locator(".fd-question", has_text="Question 7 about")
    wait_until(lambda: _in_view(page, question), page)

    # The rail stays within the feed and its marks scroll, so every turn can be reached.
    log = page.locator(".flowdash-explore .chat-feed-log").bounding_box()
    box = rail.bounding_box()
    assert box["y"] + box["height"] <= log["y"] + log["height"]
    marks = rail.locator(".marks-scroll")
    assert marks.evaluate("e => e.scrollHeight > e.clientHeight")
    # Scrolled by the reader, the marks stay where they are when the rail redraws.
    marks.evaluate("e => { e.scrollTop = e.scrollHeight }")
    page.evaluate(_REDRAW)
    assert marks.evaluate("e => e.scrollTop + e.clientHeight >= e.scrollHeight - 1")
    last = _marks(page).last
    box = last.bounding_box()
    view = marks.bounding_box()
    assert view["y"] <= box["y"] and box["y"] + box["height"] <= view["y"] + view["height"] + 1
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(last).to_have_attribute("aria-current", "true")
    box = last.bounding_box()
    assert box["y"] + box["height"] <= log["y"] + log["height"]
    question = page.locator(".fd-question", has_text="Question 19 about")
    wait_until(lambda: _in_view(page, question), page)


@pytest.mark.parametrize("width", [360, 390, "drawer"])
def test_find_with_earlier_matches_keeps_close_in_reach_when_narrow(page, monkeypatch, width):
    if width == "drawer":
        _long_chat(page, monkeypatch, width=1440, height=900, drawer=True)
        bar = page.locator(".explore-dock-header")
        box = bar.bounding_box()
        width = box["x"] + box["width"]
    else:
        _long_chat(page, monkeypatch, width=width, height=844)
        bar = page.locator(".fd-chat-bar")
    bar.get_by_role("button", name="Find in chat (Ctrl+F)").click()
    field = bar.locator(".fd-find-field input")
    expect(field).to_be_focused()
    field.press_sequentially("question")
    count = page.locator(".fd-chat-find .count")
    expect(count).to_have_text("1 of 8 · 12 earlier")
    earlier = bar.get_by_role("button", name="Earlier")
    close = bar.get_by_role("button", name="Close find")
    for button in (earlier, close, field):
        box = button.bounding_box()
        assert 0 <= box["x"] and box["x"] + box["width"] <= width + 0.5, button
    _shot(page, f"find-narrow-earlier-{width}")
    # Away from the toggle it opened with, whose spot Next match's tooltip now covers.
    page.mouse.move(0, 400)
    close.click()
    expect(field).to_be_hidden()


#: Records each Ctrl+F and Alt+arrow that reached the page's end, and whether it was handled.
_WATCH_KEYS = """
() => {
  window.__keys = []
  window.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") window.__keys.push(`f:${e.defaultPrevented}`)
    if (e.altKey && e.key.startsWith("Arrow")) window.__keys.push(`${e.key}:${e.defaultPrevented}`)
  })
}
"""


def test_earlier_selects_the_latest_earlier_match_of_many(page, monkeypatch):
    _long_chat(page, monkeypatch)
    page.locator(".fd-chat-bar").get_by_role("button", name="Find in chat (Ctrl+F)").click()
    page.locator(".fd-find-field input").fill("Question")
    count = page.locator(".fd-chat-find .count")
    expect(count).to_have_text("1 of 8 · 12 earlier")
    page.locator(".fd-chat-find").get_by_role("button", name="Earlier").click()
    # Question 11 is the latest of those paged out, the 8th hit of the 16 on the page.
    expect(count).to_have_text("8 of 16 · 4 earlier", timeout=PAGE_IN_TIMEOUT)
    expect(page.locator(".fd-chat-find .rail .position")).to_have_text("12/20")
    wait_until(lambda: page.evaluate(_CURRENT_IN_VIEW), page)


def test_a_second_earlier_while_the_page_is_held_does_not_cancel_the_jump(page, monkeypatch):
    socket = HeldSocket(page)
    _long_chat(page, monkeypatch)
    page.locator(".fd-chat-bar").get_by_role("button", name="Find in chat (Ctrl+F)").click()
    page.locator(".fd-find-field input").fill("harbour")
    count = page.locator(".fd-chat-find .count")
    earlier = page.locator(".fd-chat-find").get_by_role("button", name="Earlier")
    expect(count).to_have_text("1 earlier")
    socket.hold("server")
    earlier.dblclick()
    socket.release()
    expect(count).to_have_text("1 of 1", timeout=PAGE_IN_TIMEOUT)
    expect(page.locator(".fd-chat-find .rail .position")).to_have_text("7/20")
    wait_until(lambda: page.evaluate(_CURRENT_IN_VIEW), page)


def test_find_folds_case_alike_on_the_page_and_in_earlier_requests(page, monkeypatch):
    # Straße pages in the turns from its own on, which leaves İzmir paged out.
    _long_chat(page, monkeypatch, topics={1: "İzmir", 3: "Straße"})
    page.locator(".fd-chat-bar").get_by_role("button", name="Find in chat (Ctrl+F)").click()
    field = page.locator(".fd-find-field input")
    count = page.locator(".fd-chat-find .count")
    earlier = page.locator(".fd-chat-find").get_by_role("button", name="Earlier")

    # Paged out, then paged in: the same query finds the same, as "ß" is not "ss" nor "İ" "i".
    for query, other in (("STRAßE", "strasse"), ("İZMIR", "izmir")):
        field.fill(other)
        expect(count).to_have_text("No results")
        field.fill(query)
        expect(count).to_have_text("1 earlier")
        earlier.click()
        expect(count).to_have_text("1 of 1", timeout=PAGE_IN_TIMEOUT)
        field.fill(other)
        expect(count).to_have_text("No results")
        field.fill(query)
        expect(count).to_have_text("1 of 1")


def test_earlier_selects_only_its_own_query_s_hit(page, monkeypatch):
    socket = HeldSocket(page)
    apps = _long_chat(page, monkeypatch)
    page.locator(".fd-chat-bar").get_by_role("button", name="Find in chat (Ctrl+F)").click()
    field = page.locator(".fd-find-field input")
    count = page.locator(".fd-chat-find .count")
    earlier = page.locator(".fd-chat-find").get_by_role("button", name="Earlier")

    # Asked for another query while Earlier pages in, find keeps that query's
    # first hit, on question 12, rather than jumping to the latest paged in.
    field.fill("harbour")
    expect(count).to_have_text("1 earlier")
    socket.hold("server")
    earlier.click()
    field.fill("question")
    socket.release()
    expect(_marks(page)).to_have_count(16, timeout=PAGE_IN_TIMEOUT)
    expect(count).to_have_text("9 of 16 · 4 earlier", timeout=PAGE_IN_TIMEOUT)

    # A page that comes in without a hit of its query leaves nothing pending for the next one.
    feed = apps[0]._editor.explore_feed
    monkeypatch.setattr(
        feed, "_older_matches", lambda query: [len(feed._older) - 1] if feed._older else []
    )
    field.fill("harbour")
    expect(count).to_have_text("1 of 1 · 1 earlier")
    earlier.click()
    expect(_marks(page)).to_have_count(20, timeout=PAGE_IN_TIMEOUT)
    expect(count).to_have_text("1 of 1")
    field.fill("question")
    expect(count).to_have_text(re.compile(r"^1 of \d+$"))


def test_after_the_outline_scrolls_alt_arrows_go_on_from_its_turn(page):
    _serve_chat(page, width=1440)
    outline = page.locator(".fd-chat-outline")
    expect(outline.get_by_text("In this chat")).to_be_visible()
    position = page.locator(".fd-chat-find .rail .position")
    page.locator(".fd-question").last.click()
    page.keyboard.press("Control+f")
    field = page.locator(".fd-find-field input")
    field.press_sequentially("Anything else")
    expect(page.locator(".fd-chat-find .count")).to_have_text("1 of 1")
    field.press("Escape")
    expect(position).to_have_text("5/5")

    # The outline brings the first answer into view, which is the turn being read.
    outline.locator(".MuiListItemButton-root").first.click()
    expect(position).to_have_text("1/5")
    page.keyboard.press("Alt+ArrowDown")
    expect(position).to_have_text("2/5")
    second = page.locator(".fd-question", has_text=QUESTIONS[1])
    wait_until(lambda: _in_view(page, second), page)


def test_the_inspector_sheet_on_a_phone_keeps_its_keys(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 390, "height": 800})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True, configure_layout=_attachments)
    _ask_all(page, apps)
    page.evaluate(_WATCH_KEYS)
    attach = page.locator(".flowdash-explore").get_by_role("button", name="Attach file")
    attach.click()
    dialog = page.get_by_role("dialog", name="Attachment")
    close = dialog.get_by_role("button", name="Close inspector")
    expect(close).to_be_focused()
    field = page.locator(".fd-find-field input")

    # In the sheet, Ctrl+F is the browser's find and Alt+arrows are left alone.
    page.keyboard.press("Control+f")
    page.keyboard.press("Alt+ArrowUp")
    expect(close).to_be_focused()
    expect(field).to_be_hidden()
    assert page.evaluate("window.__keys") == ["f:false", "ArrowUp:false"]

    # Closed, the chat has them again.
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(attach).to_be_focused()
    page.keyboard.press("Control+f")
    expect(field).to_be_focused()
    assert page.evaluate("window.__keys")[-1] == "f:true"
