"""UI tests: one update reaches the browser as one message, so the page never draws its steps."""

import json
import re

import pytest
from panel.tests.util import wait_until

from panel_flowdash import FlowDash
from tests.ui.test_ui_command_palette import _open_with_keyboard, _serve_app, _store_with
from tests.ui.test_ui_spec_settings import Chart, Rows
from tests.ui.util import (
    PatchRecorder,
    ask_button,
    model_ids,
    open_assistant,
    serve_component,
    touches,
)

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# Slow runners, e.g. Windows, take seconds for a round trip.
TIMEOUT = 15000


def test_a_spec_edit_shows_its_draft_and_its_result_each_in_one_message(page):
    editor = FlowDash(
        {"T/rows": Rows, "T/chart": Chart}, notifications=False, include_builtin_components=False
    )
    rows = editor.add_component("T/rows", position=(0, 0))
    chart = editor.add_component("T/chart", position=(320, 0))
    editor.connect(rows, "data", chart, "data")
    page.set_viewport_size({"width": 1440, "height": 900})
    recorder = PatchRecorder(page)
    serve_component(page, editor)
    page.locator(f".react-flow__node[data-id='{chart}']").click()
    wait_until(lambda: editor._flow.selection.get("nodes") == [chart], page, timeout=TIMEOUT)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    page.locator(".fd-sidecar").get_by_role("tab", name="Spec", exact=True).click()
    title = page.locator(".fd-spec-tab .fd-code-panel").get_by_role(
        "textbox", name="Title", exact=True
    )
    expect(title).to_be_visible(timeout=TIMEOUT)
    recorder.settle()
    mark = recorder.mark()

    title.fill("Capacity by year")
    title.press("Enter")
    wait_until(
        lambda: editor._component_instances[chart].spec.get("title") == "Capacity by year",
        page,
        timeout=TIMEOUT,
    )
    recorder.settle()

    panel = editor.code_panel
    run, discard = model_ids(panel.run_button), model_ids(panel.discard_button)
    restyled = recorder.since(mark, panel.run_button)
    assert restyled
    # Run is filled while there is a draft and Discard shows with it, in the same message.
    assert all(touches(events, discard) for events in restyled)
    # The draft's text arrives with Run filled, and the result with Run outlined again.
    drafted = recorder.since(mark, panel.spec_editor.editor)
    assert touches(drafted[0], run)
    (result,) = recorder.since(mark, panel._result_body)
    assert touches(result, run)


@pytest.mark.parametrize("how", ["keyboard", "palette"])
def test_undo_restores_the_canvas_and_its_status_in_one_message(page, how):
    recorder = PatchRecorder(page)
    store, (plant,) = _store_with("Plant")
    apps = []
    _serve_app(page, store, f"/asset/{plant}?edit=true", apps)
    page.get_by_role("button", name="Done").wait_for()
    editor = apps[0]._editor
    search = _open_with_keyboard(page)
    search.press_sequentially("name field")
    search.press("Enter")
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=TIMEOUT)
    recorder.settle()
    page.evaluate("document.activeElement && document.activeElement.blur()")
    mark = recorder.mark()

    if how == "keyboard":
        page.keyboard.press("ControlOrMeta+z")
    else:
        search = _open_with_keyboard(page)
        search.press_sequentially("undo")
        expect(page.get_by_role("option").first).to_contain_text("Added")
        search.press("Enter")
    wait_until(lambda: len(editor._tile_items) == 1, page, timeout=TIMEOUT)
    recorder.settle()

    recorder.assert_one_message(mark, editor._flow)
    (restored,) = recorder.since(mark, editor._flow)
    text = json.dumps(restored)
    # The canvas loses the node in the message that says how many nodes are up to date.
    assert any(e.get("attr") == "nodes" for e in restored)
    assert "1/1 up to date" in text, text[:2000]


def _agent():
    from pydantic_ai import Agent

    from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
    from tests.test_agent_tools import scripted

    return Agent(
        scripted(("add_node", {"component": "Test/note", "name": "memo"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def test_the_inspector_folds_and_the_drawer_opens_each_in_one_message(page):
    pytest.importorskip("pydantic_ai")
    from tests.ui.test_ui_shell import _serve_app as serve_app, _store_with as store_with

    page.set_viewport_size({"width": 1700, "height": 900})
    recorder = PatchRecorder(page)
    store, (dash,) = store_with("Plant")
    apps = []
    serve_app(page, store, f"/asset/{dash}?edit=true", apps, agent=_agent())
    page.get_by_role("button", name="Done").wait_for()
    inspector, drawer = apps[0]._editor._inspector, apps[0]._agent_session.drawer
    wait_until(lambda: inspector.visible and not inspector.collapsed, page, timeout=TIMEOUT)
    recorder.settle()

    # The buttons swap as the column folds: never both shown, or neither.
    mark = recorder.mark()
    page.get_by_role("button", name="Hide inspector").first.click()
    wait_until(lambda: inspector.collapsed, page, timeout=TIMEOUT)
    recorder.settle()
    _assert_swapped_together(recorder, mark, inspector)

    mark = recorder.mark()
    page.get_by_role("button", name="Show inspector").first.click()
    wait_until(lambda: not inspector.collapsed, page, timeout=TIMEOUT)
    recorder.settle()
    _assert_swapped_together(recorder, mark, inspector)

    # The drawer opens with the toggle that says it is open.
    mark = recorder.mark()
    ask_button(page).click()
    wait_until(lambda: drawer.open, page, timeout=TIMEOUT)
    recorder.settle()
    recorder.assert_one_message(mark, drawer._drawer, drawer.toggle)
    (opened,) = recorder.since(mark, drawer._drawer)
    assert {"open", "expanded"} <= {e.get("attr") for e in opened}


def test_a_node_the_assistant_adds_reaches_the_canvas_in_one_message(page):
    pytest.importorskip("pydantic_ai")
    from tests.ui.test_ui_shell import _serve_app as serve_app, _store_with as store_with

    recorder = PatchRecorder(page)
    store, (dash,) = store_with("Plant")
    apps = []
    serve_app(page, store, f"/asset/{dash}?edit=true", apps, agent=_agent())
    page.get_by_role("button", name="Done").wait_for()
    editor = apps[0]._editor
    open_assistant(page)
    composer = page.get_by_placeholder(re.compile("^Ask the agent"))
    expect(composer).to_be_visible(timeout=TIMEOUT)
    recorder.settle()
    mark = recorder.mark()

    composer.fill("add a note")
    composer.press("Enter")
    wait_until(lambda: len(editor._flow.nodes) == 2, page, timeout=30000)
    recorder.settle(quiet_ms=1500)

    # The node, its views and the count that redraws the canvas come together.
    placed = next(m for m in recorder.since(mark, editor._flow) if _attrs(m) & {"nodes"})
    assert {"nodes", "_views", "_node_update_count"} <= _attrs(placed), _attrs(placed)


def _attrs(events):
    return {e.get("attr") for e in events}


def _assert_swapped_together(recorder, mark, inspector):
    buttons = model_ids(inspector.collapse_button, inspector.expand_button)
    shown = [
        events
        for events in recorder.since(mark)
        if any(
            e.get("attr") == "visible" and (e.get("model") or {}).get("id") in buttons
            for e in events
        )
    ]
    assert len(shown) == 1, [_attrs(m) for m in shown]
    (events,) = shown
    assert (
        len(
            {
                e["model"]["id"]
                for e in events
                if e.get("attr") == "visible" and e["model"]["id"] in buttons
            }
        )
        == 2
    )
