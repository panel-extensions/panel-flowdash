"""UI tests for the chat page: its bar, "What I did", follow-ups, a failed run and the phone layout."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.ui.chat_page import OUTLINE_BREAKPOINT, READING_WIDTH

from ..test_agent_tools import scripted
from .test_ui_shell import _serve_app
from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _serve_chat(page, agent, width=1280):
    store = MemoryAssetStore()
    chat = store.create_asset(resolve_identity().user, "Notes", kind=CHAT_KIND)
    apps = []
    page.set_viewport_size({"width": width, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
    )
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    return explore, apps


def _ask(page, explore, apps, question):
    composer = explore.locator("textarea").first
    composer.fill(question)
    composer.press("Enter")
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


def _note_agent():
    return Agent(
        scripted(("add_node", {"component": "Test/note", "name": "memo"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def test_a_chat_reads_as_a_column_with_its_own_bar_and_what_i_did(page):
    explore, apps = _serve_chat(page, _note_agent())

    # A chat's bar, and none of a dashboard's chrome.
    bar = page.locator(".fd-chat-bar")
    expect(bar.get_by_text("Notes", exact=True)).to_be_visible()
    expect(bar.get_by_role("button", name="Make a dashboard")).to_be_visible()
    for name in ("Edit", "Refresh", "Dashboard", "Report"):
        expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)
    expect(explore.locator("textarea").first).to_have_attribute("placeholder", "Ask a follow-up…")

    _ask(page, explore, apps, "Write me a note")
    expect(bar.get_by_text("1 answer · today", exact=False)).to_be_visible()
    question = page.locator(".fd-question", has_text="Write me a note")
    expect(question.locator(".chat-message-meta")).to_have_css("opacity", "1")

    # One sentence for the steps, opening to a row per step in plain words.
    summary = page.locator(".pa-step-list-summary button")
    expect(summary).to_contain_text("Added note")
    expect(page.get_by_text("Model", exact=True)).to_have_count(0)
    summary.click()
    steps = page.locator(".pa-step-list [role='list']")
    expect(steps.get_by_role("listitem", name="Added note. as memo")).to_be_visible()
    expect(page.get_by_role("button", name="Show model calls")).to_be_visible()
    page.get_by_role("button", name="Show model calls").click()
    expect(page.locator(".pa-model-call-list")).to_contain_text("in ·")
    page.get_by_role("button", name="Open the trace").click()
    expect(
        page.locator(".fd-answer-trace").get_by_text("The trace of this answer")
    ).to_be_visible()
    page.keyboard.press("Escape")

    # The reading column and the composer share one centred width.
    box = page.locator(".pa-step-list").bounding_box()
    composer = explore.locator(".chat-interface-input-container textarea").first.bounding_box()
    assert box["width"] <= READING_WIDTH + 1
    assert abs((box["x"] + box["width"] / 2) - (composer["x"] + composer["width"] / 2)) < 40


# Resolves with the element's scroll position once it has held for 40 frames, after the
# feed has finished following its latest message.
_SETTLED = """
(el) => new Promise((resolve) => {
  let last = el.scrollTop, still = 0
  const tick = () => {
    still = el.scrollTop === last ? still + 1 : 0
    last = el.scrollTop
    still >= 40 ? resolve(last) : requestAnimationFrame(tick)
  }
  requestAnimationFrame(tick)
})
"""


# Records the lowest and highest scrollTop the element has on any frame from now on.
_WATCH_SCROLL = """
(el) => {
  el._fdMin = el._fdMax = el.scrollTop
  el._fdStop = false
  const tick = () => {
    el._fdMin = Math.min(el._fdMin, el.scrollTop)
    el._fdMax = Math.max(el._fdMax, el.scrollTop)
    if (!el._fdStop) requestAnimationFrame(tick)
  }
  requestAnimationFrame(tick)
}
"""


def test_opening_the_trace_keeps_the_chat_where_it_was(page):
    # Ten steps make the answer taller than the chat, so the chat scrolls.
    agent = Agent(
        scripted(
            *(("add_node", {"component": "Test/note", "name": f"memo{i}"}) for i in range(10))
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    explore, apps = _serve_chat(page, agent)
    _ask(page, explore, apps, "Write me notes")
    summary = page.locator(".pa-step-list-summary button")
    expect(summary).to_contain_text("Added note")
    summary.click()
    expect(page.locator(".pa-step-list [role='list']")).to_be_attached()
    calls = page.get_by_role("button", name="Show model calls")
    calls.scroll_into_view_if_needed()
    calls.click()
    trace = page.get_by_role("button", name="Open the trace")
    log = explore.locator(".chat-feed-log").first
    log.evaluate(_SETTLED)
    trace.scroll_into_view_if_needed()
    position = log.evaluate(_SETTLED)
    assert position > 0
    log.evaluate(_WATCH_SCROLL)

    trace.click()
    dialog = page.locator(".fd-answer-trace .MuiDialog-container")
    expect(dialog.get_by_text("The trace of this answer")).to_be_visible()
    expect(dialog.locator(".sv-question")).to_have_text("Write me notes")
    expect(dialog).to_have_css("opacity", "1")
    log.evaluate("(el) => { el._fdStop = true }")
    # Opening a dialog lays out the whole page again; the chat must not jump behind it, not
    # even for a frame. pmui's Feed does until panel-extensions/panel-material-ui#900 ships,
    # so only this final comparison is an expected failure and a broken setup above still
    # fails the test. T644 tracks deleting this branch once pmui releases #900.
    lowest, highest, final = log.evaluate("(el) => [el._fdMin, el._fdMax, el.scrollTop]")
    if (lowest, highest, final) != (position, position, position):
        pytest.xfail(
            f"panel-material-ui's Feed moved the chat from {position} (lowest {lowest}, "
            f"highest {highest}, ending at {final}) during the layout pass "
            "(panel-extensions/panel-material-ui#900, T644)"
        )


def _per_question_agent():
    """An agent adding a note for each question, then answering."""
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )
    from pydantic_ai.models.function import DeltaToolCall

    def model(messages, info):
        asked = [
            i
            for i, m in enumerate(messages)
            if isinstance(m, ModelRequest) and any(isinstance(p, UserPromptPart) for p in m.parts)
        ]
        since = messages[asked[-1] :] if asked else messages
        done = any(isinstance(p, ToolReturnPart) for m in since for p in getattr(m, "parts", []))
        if done:
            return ModelResponse(parts=[TextPart("Here it is.")])
        n = len(asked)
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "add_node",
                    {"component": "Test/note", "name": f"note_{n}"},
                    tool_call_id=f"c{n}",
                )
            ]
        )

    async def stream(messages, info):
        for i, part in enumerate(model(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                yield {
                    i: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return Agent(
        FunctionModel(model, stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def test_a_follow_up_stacks_as_a_turn_and_the_outline_lists_the_answers(page):
    explore, apps = _serve_chat(page, _per_question_agent(), width=1440)
    _ask(page, explore, apps, "Write me a note")
    _ask(page, explore, apps, "And another one")
    expect(page.locator(".fd-follow-up", has_text="And another one")).to_be_visible()
    outline = page.locator(".fd-chat-outline")
    expect(outline.get_by_text("In this chat")).to_be_visible()
    expect(outline.get_by_text("note_1", exact=True)).to_be_visible()
    expect(outline.get_by_text("note_2", exact=True)).to_be_visible()

    # The outline sits beside the reading column, clear of it.
    column = page.locator(".pa-step-list").first.bounding_box()
    composer = explore.locator(".chat-interface-input-container textarea").first.bounding_box()
    left = outline.bounding_box()["x"]
    assert column["x"] + column["width"] <= left
    assert composer["x"] + composer["width"] <= left


@pytest.mark.parametrize("width", [1100, OUTLINE_BREAKPOINT - 1])
def test_below_the_outline_breakpoint_the_column_keeps_its_width(page, width):
    explore, apps = _serve_chat(page, _per_question_agent(), width=width)
    _ask(page, explore, apps, "Write me a note")
    _ask(page, explore, apps, "And another one")
    expect(page.locator(".fd-follow-up", has_text="And another one")).to_be_visible()
    expect(page.locator(".fd-chat-outline")).to_be_hidden()
    column = page.locator(".pa-step-list").first.bounding_box()
    assert column["width"] > READING_WIDTH - 40
    assert column["x"] + column["width"] <= width


def test_a_failed_run_offers_retry_and_says_nothing_changed(page):
    calls = []

    def fail(messages, info):
        calls.append(1)
        raise TimeoutError("Request timed out after 60 s")

    async def stream(messages, info):
        fail(messages, info)
        yield ""

    agent = Agent(
        FunctionModel(fail, stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    explore, apps = _serve_chat(page, agent)
    _ask(page, explore, apps, "Write me a note")
    notice = page.locator(".pa-notice.error")
    expect(notice.get_by_text("The model didn't answer in time")).to_be_visible()
    expect(notice).to_contain_text("Nothing in this chat was changed.")
    notice.get_by_role("button", name="Show details").click()
    expect(notice.locator(".pa-notice-details")).to_contain_text("timed out")
    asked = len(calls)
    notice.get_by_role("button", name="Retry").click()
    wait_until(lambda: len(calls) > asked, page, timeout=AGENT_RUN_TIMEOUT)


def test_on_a_phone_the_chat_bar_has_back_title_and_menu(page):
    explore, apps = _serve_chat(page, _note_agent(), width=390)
    bar = page.locator(".fd-chat-bar")
    expect(bar.get_by_role("button", name="Back to chats")).to_be_visible()
    expect(bar.get_by_text("Notes", exact=True)).to_be_visible()
    expect(bar.get_by_role("button", name="Make a dashboard")).to_be_hidden()
    _ask(page, explore, apps, "Write me a note")
    expect(page.locator(".pa-step-list-summary button")).to_be_visible()
    width = page.evaluate("() => document.documentElement.scrollWidth")
    assert width <= 390
    bar.locator(".fd-chat-menu button").click()
    expect(page.get_by_role("menuitem", name="Make a dashboard")).to_be_visible()
