"""UI tests for the chat page: its bar, "What I did", follow-ups, a failed run and the phone layout."""

import asyncio
import threading

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import DataChip, MemoryAssetStore
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.ui.chat_page import OUTLINE_BREAKPOINT, READING_WIDTH
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app

from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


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
  return el.scrollTop
}
"""


def _serve_chat(page, agent, width=1280, **params):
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
        **params,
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

    expect(page.locator(".fd-chat-split")).to_have_count(0)
    expect(page.get_by_role("button", name="Attach file")).to_have_count(0)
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


def test_opening_the_trace_keeps_the_chat_where_it_was(page):
    """The chat must stay put on every frame as the trace opens (panel-material-ui#900)."""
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
    feed = apps[0]._editor.explore_feed.chat.feed._chat_log

    def scroll_to_trace():
        # While following the latest message the feed ignores changes to the visible range.
        trace.scroll_into_view_if_needed()
        position, bottom = log.evaluate("el => [el.scrollTop, el.scrollHeight - el.clientHeight]")
        assert 0 < position < bottom
        assert feed.scroll_position == position
        assert feed.visible_range is not None and feed.visible_range[1] < len(feed.objects)

    wait_until(scroll_to_trace, page, timeout=AGENT_RUN_TIMEOUT)
    position = log.evaluate(_WATCH_SCROLL)

    dialog = page.locator(".fd-answer-trace .MuiDialog-container")

    def open_trace():
        # The feed re-renders its rows while it settles, which can swallow a click on a stale button.
        if not dialog.get_by_text("The trace of this answer").is_visible():
            trace.click()
        expect(dialog.get_by_text("The trace of this answer")).to_be_visible(timeout=3000)

    wait_until(open_trace, page, timeout=AGENT_RUN_TIMEOUT)
    expect(dialog.get_by_text("The trace of this answer")).to_be_visible()
    expect(dialog.locator(".sv-question")).to_have_text("Write me notes")
    expect(dialog).to_have_css("opacity", "1")
    lowest, highest, final = log.evaluate(
        "(el) => { el._fdStop = true; return [el._fdMin, el._fdMax, el.scrollTop] }"
    )
    assert lowest == highest == final == position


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


def _attachments(app, content, route):
    feed = app.editor.explore_feed
    if feed.chat_configured:
        return
    attach = pn.ui.IconButton(icon="attach_file", aria_label="Attach file", margin=0)

    def preview(_event):
        view = pn.ui.Column(
            pn.ui.Typography("May production report", variant="h6", margin=0),
            pn.ui.Markdown("The North site produced **42 MWh** in May."),
            pn.ui.TextInput(label="Selected excerpt", value="42 MWh", sizing_mode="stretch_width"),
        )
        feed.open_inspector(view, title="Attachment")

    attach.on_click(preview)
    feed.configure_chat(inspector=True, composer_action=attach)


def _chips(_identity):
    return [
        DataChip("may", "May", kind="file", icon="description"),
        DataChip("north", "North", kind="excerpt", icon="format_quote"),
    ]


def test_chat_inspector_folds_the_outline_and_keeps_the_same_view_on_a_phone(page):
    explore, apps = _serve_chat(
        page, _per_question_agent(), width=1440, configure_layout=_attachments, data_chips=_chips
    )
    _ask(page, explore, apps, "Write me a note")
    _ask(page, explore, apps, "And another one")
    outline = explore.get_by_text("In this chat")
    expect(outline).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    scope = explore.locator(".fd-chat-scope")
    scope.click()
    page.get_by_text("May", exact=True).click()
    expect(scope).to_contain_text("May")
    expect(page.get_by_text("North", exact=True)).to_be_hidden()
    composer = explore.get_by_placeholder("Ask a follow-up…")
    composer.fill("How much did the North site produce?")
    attach = explore.get_by_role("button", name="Attach file")
    attach.press("Enter")
    dialog = page.get_by_role("dialog", name="Attachment")
    close = dialog.get_by_role("button", name="Close inspector")
    expect(close).to_be_focused()
    expect(outline).to_be_hidden()
    separator = explore.get_by_role("separator", name="Resize chat")
    expect(separator).to_have_attribute("aria-valuemin", "10")
    expect(separator).to_have_attribute("aria-valuemax", "90")
    before = dialog.bounding_box()["width"]
    page.keyboard.press("Shift+Tab")
    expect(separator).to_be_focused()
    separator.press("ArrowLeft")
    wait_until(lambda: dialog.bounding_box()["width"] > before + 20, page)
    expect(separator).to_be_focused()
    page.keyboard.press("Tab")
    expect(close).to_be_focused()
    page.keyboard.press("Tab")
    excerpt = dialog.get_by_role("textbox")
    expect(excerpt).to_be_focused()
    excerpt.fill("North: 42 MWh")
    page.set_viewport_size({"width": 390, "height": 800})
    expect(dialog).to_have_css("position", "fixed")
    expect(separator).to_be_hidden()
    expect(excerpt).to_be_focused()
    expect(excerpt).to_have_value("North: 42 MWh")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(attach).to_be_focused()
    expect(composer).to_have_value("How much did the North site produce?")
    expect(scope).to_contain_text("May")
    attach.click()
    expect(close).to_be_focused()
    page.set_viewport_size({"width": 1440, "height": 800})
    expect(separator).to_be_visible()
    expect(close).to_be_focused()
    gutter = separator.bounding_box()
    x, y = gutter["x"] + gutter["width"] / 2, gutter["y"] + 50
    before = dialog.bounding_box()["width"]
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 80, y, steps=4)
    page.mouse.up()
    wait_until(lambda: dialog.bounding_box()["width"] < before - 40, page)
    expect(close).to_be_focused()
    close.click()
    expect(attach).to_be_focused()
    expect(outline).to_be_visible()
    expect(composer).to_have_value("How much did the North site produce?")


def test_replacing_the_inspector_view_keeps_escape_and_returns_to_the_latest_trigger(page):
    def configure(app, content, route):
        feed = app.editor.explore_feed
        if feed.chat_configured:
            return
        preview = pn.ui.Button(label="Preview")
        replace = pn.ui.Button(label="Next page")
        details = pn.ui.Button(label="Details")
        preview.on_click(lambda _: feed.open_inspector(replace))
        replace.on_click(lambda _: feed.open_inspector(pn.ui.Markdown("Page two")))
        details.on_click(
            lambda _: feed.open_inspector(pn.ui.Markdown("Paragraph\n\n" * 80 + "File details"))
        )
        feed.configure_chat(inspector=True, composer_action=pn.ui.Row(preview, details))

    explore, _ = _serve_chat(page, _note_agent(), configure_layout=configure)
    preview = explore.get_by_role("button", name="Preview", exact=True)
    details = explore.get_by_role("button", name="Details", exact=True)
    close = page.get_by_role("button", name="Close inspector")
    preview.press("Enter")
    page.get_by_role("button", name="Next page").press("Enter")
    expect(page.get_by_text("Page two")).to_be_visible()
    expect(close).to_be_focused()
    page.keyboard.press("Escape")
    expect(preview).to_be_focused()

    preview.press("Enter")
    expect(close).to_be_focused()
    details.press("Enter")
    last = page.get_by_text("File details", exact=True)
    last.scroll_into_view_if_needed()
    expect(last).to_be_in_viewport()
    expect(close).to_be_focused()
    page.keyboard.press("Escape")
    expect(details).to_be_focused()


def test_inspector_fills_available_height_and_sheet_dismisses_on_backdrop_click(page):
    def configure(app, content, route):
        feed = app.editor.explore_feed
        if feed.chat_configured:
            return
        preview = pn.ui.Button(label="Preview")
        view = pn.ui.Column(sizing_mode="stretch_both", css_classes=["source-view"])
        preview.on_click(lambda _: feed.open_inspector(view, title="Source"))
        feed.configure_chat(inspector=True, composer_action=preview)

    explore, _ = _serve_chat(page, _note_agent(), configure_layout=configure)
    preview = explore.get_by_role("button", name="Preview", exact=True)
    preview.click()
    dialog = page.get_by_role("dialog", name="Source")
    view = dialog.locator(".source-view")
    expect(dialog).to_be_visible()
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 800})
        expect(dialog).to_have_css("position", "fixed" if width == 390 else "relative")
        expect(view).to_be_visible()
        wait_until(
            lambda: view.bounding_box()["height"] > dialog.bounding_box()["height"] * 0.8,
            page,
        )
    page.mouse.click(100, 40)
    expect(dialog).to_be_hidden()
    expect(preview).to_be_focused()


def test_retiring_the_session_clears_the_open_inspector(page):
    closed = []

    def configure(app, content, route):
        feed = app.editor.explore_feed
        if feed.chat_configured:
            return
        end = pn.ui.Button(label="End session")
        end.on_click(lambda _: app._retire_session(notice="Access ended"))
        open_view = pn.ui.Button(label="Inspect")
        open_view.on_click(lambda _: feed.open_inspector(end, title="Private view"))
        feed.configure_chat(
            inspector=True, composer_action=open_view, on_close=lambda: closed.append(True)
        )

    explore, apps = _serve_chat(page, _note_agent(), configure_layout=configure)
    explore.get_by_role("button", name="Inspect").click()
    page.get_by_role("button", name="End session").click()
    expect(page.get_by_text("Access ended")).to_be_visible()
    expect(page.get_by_role("dialog", name="Private view")).to_have_count(0)
    assert closed == [True]
    assert not apps[0].editor.explore_feed.inspector.body.objects


def test_inspecting_while_streaming_keeps_the_readers_place_and_draft(page):
    finish = threading.Event()

    async def stream(messages, info):
        yield "\n\n".join(f"Reading {i}" for i in range(75))
        yield "\n\nMeasuring production"
        await asyncio.to_thread(finish.wait, 40)
        yield "\n\nDone measuring"

    agent = Agent(FunctionModel(stream_function=stream))
    explore, apps = _serve_chat(page, agent, configure_layout=_attachments)
    composer = explore.locator("textarea").first
    composer.fill("Check production")
    composer.press("Enter")
    try:
        expect(explore.get_by_text("Measuring production")).to_be_visible(
            timeout=AGENT_RUN_TIMEOUT
        )
        composer.fill("Compare with April")
        log = explore.locator(".chat-feed-log").first
        feed = apps[0].editor.explore_feed.chat.feed._chat_log

        def scroll_up():
            log.evaluate("el => el.scrollTop = 300")
            return feed.scroll_position == 300

        wait_until(scroll_up, page)
        position = log.evaluate(_WATCH_SCROLL)
        attach = explore.get_by_role("button", name="Attach file")
        attach.click()
        close = page.get_by_role("button", name="Close inspector")
        expect(close).to_be_focused()
        close.click()
        expect(attach).to_be_focused()
        assert apps[0].editor.explore_feed.state.running
        assert log.evaluate("el => { el._fdStop = true; return [el._fdMin, el._fdMax] }") == [
            position,
            position,
        ]
    finally:
        finish.set()
    expect(explore.get_by_text("Done measuring")).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    expect(composer).to_have_value("Compare with April")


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

    # Rename through the menu and keep the title with the check, without Enter.
    page.get_by_role("menuitem", name="Rename").click()
    field = bar.locator(".fd-chat-title-field input")
    expect(field).to_be_visible()
    field.fill("Fleet notes")
    check = bar.locator(".fd-chat-title-save button")
    expect(check).to_be_in_viewport(ratio=1)
    check.click()
    expect(bar.locator(".fd-chat-title")).to_have_text("Fleet notes")
    expect(field).to_be_hidden()


def _composer_box(explore):
    return explore.locator(
        ".chat-interface-input-container .MuiOutlinedInput-root"
    ).first.bounding_box()


def _assert_edges_match(label, box, target, *, check_left=True, check_right=True):
    assert box is not None and target is not None, f"Missing bounding box for {label}"
    if check_left:
        assert abs(box["x"] - target["x"]) <= 1.0, (
            f"{label} left {box['x']} != composer left {target['x']}"
        )
    if check_right:
        box_right = box["x"] + box["width"]
        target_right = target["x"] + target["width"]
        assert abs(box_right - target_right) <= 1.0, (
            f"{label} right {box_right} != composer right {target_right}"
        )


@pytest.mark.parametrize(
    "width,scheme,split",
    [
        (1280, "light", False),
        (1280, "dark", False),
        (1280, "light", True),
        (1280, "dark", True),
        (390, "light", False),
        (390, "dark", False),
    ],
)
def test_turn_items_and_composer_share_one_column(page, width, scheme, split):
    explore, apps = _serve_chat(
        page,
        _per_question_agent(),
        width=width,
        configure_layout=_attachments if split else None,
        page_options={"dark_theme": scheme == "dark"},
    )
    _ask(page, explore, apps, "Write me a note about this dataset")
    if split:
        explore.get_by_role("button", name="Attach file").click()
        expect(page.get_by_role("dialog", name="Attachment")).to_be_visible()

    bubble = explore.locator(".fd-question .MuiPaper-root").first
    steps = explore.locator(".pa-step-list").first
    answer = explore.locator(".fd-turn-answer .fd-turn-markdown").first
    card = explore.locator(".artifact-cell").first
    expect(bubble).to_be_visible()
    expect(steps).to_be_visible()
    expect(answer).to_be_visible()
    expect(card).to_be_visible()

    composer = _composer_box(explore)
    _assert_edges_match("question bubble", bubble.bounding_box(), composer, check_left=False)
    _assert_edges_match("steps card", steps.bounding_box(), composer)
    _assert_edges_match("answer text", answer.bounding_box(), composer)
    _assert_edges_match("answer card", card.bounding_box(), composer)

    if split:
        explore_box = explore.bounding_box()
        separator = explore.get_by_role("separator", name="Resize chat").bounding_box()
        assert composer["x"] >= explore_box["x"] + 12
        assert composer["x"] + composer["width"] <= separator["x"] - 12
    else:
        assert composer["x"] >= 12
        assert composer["x"] + composer["width"] <= width - 12
