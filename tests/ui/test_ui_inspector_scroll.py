"""UI tests for the inspector's height: its header and tabs stay put while the shown tab scrolls."""

import pandas as pd
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer
from panel_agents import RunState, events as ev

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from tests._helpers.code_panel import make_editor
from tests._helpers.ui.report import DOC as REPORT_DOC, REPORT as REPORT_BLOCK
from tests.ui.util import in_session, serve_component, stable_boxes

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TIMEOUT = 15000

ROWS = pd.DataFrame({"name": [f"Row {i}" for i in range(40)], "value": range(40)})


@register(
    page=False,
    component=True,
    title="Tall",
    provides=[{"key": "table", "type": "dataframe"}, {"key": "more", "type": "dataframe"}],
)
class Tall(Viewer):
    """A component whose settings and data are taller than the inspector."""

    first = param.String(default="a")
    second = param.String(default="b")
    third = param.String(default="c")
    fourth = param.String(default="d")
    fifth = param.String(default="e")
    sixth = param.String(default="f")
    seventh = param.String(default="g")
    eighth = param.String(default="h")
    ninth = param.String(default="i")
    tenth = param.String(default="j")
    eleventh = param.String(default="k")
    twelfth = param.String(default="l")

    @param.output(param.DataFrame)
    def table(self):
        return ROWS

    # One 15-row preview just fits the Data tab at 700px; two overflow it by far more than a margin.
    @param.output(param.DataFrame)
    def more(self):
        return ROWS

    def __panel__(self):
        return "tall"


def _tab(page, name):
    return page.locator(".fd-sidecar").get_by_role("tab", name=name, exact=True)


def _wheel_under_the_tabs(page):
    """Scroll with the pointer over the tab's content, as a person does."""
    box = page.locator(".fd-sidecar").get_by_role("tablist").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] + 120)
    page.mouse.wheel(0, 5000)
    page.wait_for_timeout(300)


def _select(page, editor, node):
    page.locator(f".react-flow__node[data-id='{node}']").click()
    wait_until(lambda: editor._flow.selection.get("nodes") == [node], page, timeout=TIMEOUT)


def _resize_sidecar(page, presses):
    handle = page.get_by_role("separator", name="Resize the side panel")
    width = int(handle.get_attribute("aria-valuenow"))
    handle.focus()
    for _ in range(presses):
        page.keyboard.press("ArrowLeft")
    expect(handle).to_have_attribute("aria-valuenow", str(width + 24 * presses), timeout=TIMEOUT)


@pytest.mark.parametrize(
    ("width", "wider"), [(1440, 0), (900, 0), (1440, 6)], ids=["wide", "narrow", "resized"]
)
def test_a_tab_scrolls_inside_itself_under_the_header_and_tabs(page, width, wider):
    editor = FlowDash({"T/tall": Tall}, notifications=False, include_builtin_components=False)
    node = editor.add_component("T/tall", position=(0, 0))
    page.set_viewport_size({"width": width, "height": 700})
    serve_component(page, editor)
    _select(page, editor, node)
    if wider:
        _resize_sidecar(page, wider)
    sidecar = page.locator(".fd-sidecar")
    title = sidecar.get_by_text(editor.node_name(node), exact=True).first
    tab_bar = sidecar.get_by_role("tablist")
    expect(title).to_be_visible(timeout=TIMEOUT)
    title_box, bar_box = stable_boxes([title, tab_bar], page)

    moved = []
    for name in ("Settings", "Data", "Tile"):
        _tab(page, name).click()
        expect(_tab(page, name)).to_have_attribute("aria-selected", "true")
        if name == "Data":
            expect(sidecar.locator(".fd-data-table").last).to_be_visible(timeout=TIMEOUT)
        # The last thing in the tab, below the header's own fields, moves when the tab scrolls.
        block = sidecar.locator(".fd-data-table, input").last
        top = block.bounding_box()["y"]
        _wheel_under_the_tabs(page)
        if block.bounding_box()["y"] < top:
            moved.append(name)
        assert title.bounding_box() == title_box
        assert tab_bar.bounding_box() == bar_box
    assert {"Settings", "Data"} <= set(moved)


def test_the_spec_tab_fills_the_inspector_with_its_footer_above_the_result(page):
    editor, query = make_editor()
    page.set_viewport_size({"width": 1440, "height": 700})
    serve_component(page, editor)
    _select(page, editor, query)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    _tab(page, "Spec").click(timeout=TIMEOUT)
    panel = page.locator(".fd-spec-tab .fd-code-panel")
    expect(panel).to_be_visible(timeout=TIMEOUT)
    footer = panel.locator(".fd-code-footer-bar")
    result = panel.locator(".fd-code-panel-result")
    expect(footer).to_be_visible(timeout=TIMEOUT)

    # The code panel fits the tab, which has nothing to scroll.
    top = panel.bounding_box()["y"]
    _wheel_under_the_tabs(page)
    assert panel.bounding_box()["y"] == top
    assert panel.bounding_box()["y"] + panel.bounding_box()["height"] <= 700
    # The editor ends at its footer, which ends above the result.
    footer_box = footer.bounding_box()
    editor_box = panel.locator(".fd-code-panel-editor").bounding_box()
    assert abs(editor_box["y"] + editor_box["height"] - footer_box["y"]) <= 1
    assert footer_box["y"] + footer_box["height"] <= result.bounding_box()["y"]


def _long_run():
    steps = []
    for i in range(12):
        steps += [
            ev.ToolCallStart(
                tool_call_id=f"c{i}", tool_name="add_node", run_id="r1", timestamp=2 * i + 1
            ),
            ev.ToolCallResult(
                tool_call_id=f"c{i}", content="ok", run_id="r1", timestamp=2 * i + 2
            ),
        ]
    return RunState.from_events(
        [
            ev.RunStarted(run_id="r1", input="How much does the plant make?", timestamp=0),
            *steps,
            ev.RunFinished(run_id="r1", timestamp=100),
        ]
    )


def test_a_history_tab_added_later_scrolls_inside_itself(page):
    editor = FlowDash({}, notifications=False, mode="wiring")
    editor.import_dashboard(REPORT_DOC + REPORT_BLOCK)
    editor.agent_state = _long_run()
    page.set_viewport_size({"width": 1280, "height": 700})
    serve_component(page, editor)
    _select(page, editor, "output")
    sidecar = page.locator(".fd-sidecar")
    expect(sidecar.get_by_role("tab", name="History")).to_be_visible(timeout=TIMEOUT)

    in_session(page, editor, lambda: setattr(editor, "provenance", False))
    expect(sidecar.get_by_role("tab", name="History")).to_have_count(0, timeout=8000)
    in_session(page, editor, lambda: setattr(editor, "provenance", True))
    history = sidecar.get_by_role("tab", name="History")
    expect(history).to_be_visible(timeout=8000)
    history.click()
    question = sidecar.locator(".sv-question")
    expect(question).to_have_text("How much does the plant make?")

    # A long run overflows the tab; it scrolls under a title and tab bar that stay put.
    title = sidecar.get_by_text("output", exact=True).first
    tab_bar = sidecar.get_by_role("tablist")
    title_box, bar_box = stable_boxes([title, tab_bar], page)
    top = question.bounding_box()["y"]
    _wheel_under_the_tabs(page)
    assert question.bounding_box()["y"] < top
    assert title.bounding_box() == title_box
    assert tab_bar.bounding_box() == bar_box
    # Like the tabs built with the view, it scrolls in its own page, so its scroll position is kept per tab.
    expect(sidecar.locator(".fd-tab-page")).to_have_count(1)
    sidecar.get_by_role("button", name="Dock at bottom").click()
    expect(sidecar.get_by_role("button", name="Dock on right")).to_be_visible()
    expect(history).to_have_attribute("aria-selected", "true")
    expect(question).to_have_text("How much does the plant make?")
