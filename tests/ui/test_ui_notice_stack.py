"""UI tests of the notices docked on the composers' input, in the Explore feed and Ask's drawer."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash.agent.step_text import ChatNotice, NoticeAction
from tests._helpers.ui.phone import PHONE

from .test_ui_ask_handover import QUESTION, _serve
from .util import DASHBOARD_LOAD_TIMEOUT, _shot, ask_button, in_session

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

NOTICES = [
    (
        "model",
        "environment",
        ChatNotice(
            "warning",
            "GPT-6 Luna reached this month's limit",
            "Answers use GPT-6 Mini until the 1st.",
            icon="smart_toy",
        ),
    ),
    (
        "answer:c1",
        "needs_you",
        ChatNotice(
            "info",
            "Needs scada_raw, outside this chat",
            "Add the table or ask in a new chat.",
            (NoticeAction("Add scada_raw", "add_to_scope", primary=True),),
        ),
    ),
    ("waiting", "environment", ChatNotice("info", "Waiting for Ask's edit to finish…")),
]


def _show(notices, rows=NOTICES):
    for nid, group, notice in rows:
        notices.show(nid, notice, group=group)


def _rows(page):
    return page.locator(".pa-ns-row:visible")


def _assert_on(stack_row, composer):
    """*stack_row* ends above *composer*'s text, spanning it but for the input's padding."""
    box, input_box = stack_row.bounding_box(), composer.bounding_box()
    assert box["y"] + box["height"] <= input_box["y"]
    assert box["x"] <= input_box["x"] + 16
    assert box["x"] + box["width"] >= input_box["x"] + input_box["width"] - 16


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1400, PHONE], ids=["desktop", "phone"])
def test_the_explore_feeds_notices_sit_on_its_composer_two_at_a_time(page, scheme, width):
    apps = _serve(page, width=width, scheme=scheme)
    editor = apps[0]._editor
    if width == PHONE:
        page.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Ask").click()
    else:
        ask_button(page).click()
    composer = page.get_by_placeholder(QUESTION)
    expect(composer).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    in_session(page, editor, lambda: _show(editor.explore_feed.notices))

    # The environment comes first, whatever the order they came in; two show, the third waits.
    rows = _rows(page)
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("GPT-6 Luna reached this month's limit")
    expect(rows.nth(1)).to_contain_text("Waiting for Ask's edit to finish")
    more = page.locator(".pa-ns-more:visible")
    expect(more).to_contain_text("1 more")
    _assert_on(rows.nth(1), composer)
    for i in range(2):
        box = rows.nth(i).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width
    _shot(page, f"explore-notices-{'phone' if width == PHONE else 'desktop'}-{scheme}")

    more.get_by_role("button").click()
    expect(rows).to_have_count(3)
    expect(rows.nth(2).get_by_role("button", name="Add scada_raw")).to_be_visible()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_asks_notices_sit_on_its_input_in_a_narrow_drawer_and_float_while_it_is_closed(
    page, scheme
):
    apps = _serve(page, scheme=scheme)
    editor, session = apps[0]._editor, apps[0]._agent_session

    def open_narrow():
        editor.editable = True
        session.drawer.param.update(open=True, width=360)
        _show(session.notices, NOTICES[:2])

    in_session(page, editor, open_narrow)
    assistant = page.get_by_placeholder("Ask the agent…")
    expect(assistant).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    rows = _rows(page)
    expect(rows).to_have_count(2)
    _assert_on(rows.nth(1), assistant)
    expect(rows.nth(1).get_by_role("button", name="Add scada_raw")).to_be_visible()
    _shot(page, f"drawer-notices-360-{scheme}")

    # Closed, the drawer floats the same notices at the foot of the page.
    in_session(page, editor, lambda: setattr(session.drawer, "open", False))
    expect(assistant).to_be_hidden()
    expect(rows).to_have_count(2)
    box = rows.nth(1).bounding_box()
    assert box["y"] + box["height"] <= page.viewport_size["height"]
    _shot(page, f"drawer-notices-detached-{scheme}")

    # In full screen they float over the editor, whether the drawer was open or not.
    in_session(page, editor, lambda: setattr(editor, "editable", False))
    page.get_by_role("button", name="Full screen").click()
    wait_until(lambda: editor.fullscreen, page, timeout=10000)
    expect(rows).to_have_count(2)
    for i in range(2):
        expect(rows.nth(i)).to_be_in_viewport()
    _shot(page, f"drawer-notices-fullscreen-{scheme}")
    rows.nth(0).get_by_role("button", name="Dismiss").click()
    wait_until(lambda: [i["id"] for i in session.drawer.notices.items] == ["answer:c1"], page)
    expect(rows).to_have_count(1)


def test_a_failed_answer_in_the_drawer_shows_on_its_input_with_retry(page):
    from panel_agents import events as ev

    apps = _serve(page)
    editor, session = apps[0]._editor, apps[0]._agent_session

    def fail():
        editor.editable = True
        session.drawer.param.update(open=True, width=360)
        state = session.runner.state
        state.apply(ev.RunStarted(run_id="r1", timestamp=1.0))
        state.apply(ev.RunError(run_id="r1", message="The model failed", timestamp=2.0))

    in_session(page, editor, fail)
    assistant = page.get_by_placeholder("Ask the agent…")
    expect(assistant).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    rows = _rows(page)
    expect(rows).to_have_count(1)
    expect(rows.nth(0)).to_contain_text("The answer stopped with an error")
    expect(rows.nth(0).get_by_role("button", name="Retry")).to_be_visible()
    _assert_on(rows.nth(0), assistant)
