"""UI tests of the Tool node: wiring an argument in the inspector, approving a run and seeing its result."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("panel_agents")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import FlowDash, tool_node
from panel_flowdash.tool_node import CONTEXT_KEY
from tests._helpers.tool_node import TOOL, Calls, Genes, _service, _tools

from .util import serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@pytest.fixture(autouse=True)
def clear_cache():
    tool_node._CACHE.clear()
    yield
    tool_node._CACHE.clear()


def _editor(calls, audited, arguments, config=None, **params):
    editor = FlowDash(
        {"Demo/genes": Genes},
        notifications=False,
        context={CONTEXT_KEY: _service(_tools(calls, approval=True), audited)},
        **params,
    )
    source = editor.add_component("Demo/genes", position=(0, 0))
    node = editor.add_component(
        TOOL, config={"tool": "count", "arguments": arguments, **(config or {})}, position=(320, 0)
    )
    editor.connect(source, "rows", node, "data")
    return editor, node


def test_an_argument_is_wired_to_an_input_in_the_inspector(page):
    calls, audited = Calls(), []
    editor, node = _editor(calls, audited, {}, mode="wiring")
    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, editor)
    card = page.locator(f".react-flow__node[data-id='{node}']")
    expect(card).to_be_visible(timeout=15000)
    card.click()
    argument = page.locator(".fd-tool-arg").filter(has_text="data *")
    expect(argument).to_be_visible(timeout=10000)
    expect(page.locator(".fd-tool-arg").filter(has_text="label")).to_be_visible()
    argument.get_by_label("Source").click()
    page.get_by_role("option", name="From the table input").click()
    expect(argument.get_by_text("Wired: data")).to_be_visible()
    tool = editor._component_instances[node]
    wait_until(lambda: tool.arguments == {"data": "{{ data }}"}, page)


def test_a_run_waits_for_approval_then_shows_the_result(page):
    calls, audited = Calls(), []
    editor, _node = _editor(calls, audited, {"data": "{{ data }}"}, editable=False)
    serve_component(page, editor)
    tile = page.locator(".fd-tool-node")
    expect(tile.get_by_text("Not run yet.")).to_be_visible(timeout=15000)
    tile.get_by_role("button", name="Run").click()
    expect(tile.get_by_text("count", exact=True)).to_be_visible()
    approve = tile.get_by_role("button", name="Approve and run")
    expect(approve).to_be_visible()
    expect(tile.get_by_role("button", name="Approve for me on this dashboard")).to_be_visible()
    assert calls.args == []
    approve.click()
    expect(tile.get_by_text("Count rows ran at")).to_be_visible()
    expect(tile.locator(".fd-node-mark")).to_have_css("color", "rgb(0, 137, 123)")
    expect(tile.locator("table").get_by_text("kind")).to_be_visible()
    expect(tile.get_by_role("button", name="Approve and run")).to_have_count(0)
    expect(tile.get_by_text("Approved by")).to_be_visible()
    wait_until(lambda: len(calls.args) == 1, page)
    assert [e["kind"] for e in audited] == ["approval", "tool_call"]


def test_a_node_asking_every_run_offers_no_standing_approval(page):
    calls, audited = Calls(), []
    editor, _node = _editor(
        calls, audited, {"data": "{{ data }}"}, {"approval": "always"}, editable=False
    )
    serve_component(page, editor)
    tile = page.locator(".fd-tool-node")
    expect(tile.get_by_text("Not run yet.")).to_be_visible(timeout=15000)
    tile.get_by_role("button", name="Run").click()
    expect(tile.get_by_role("button", name="Approve and run")).to_be_visible()
    expect(tile.get_by_role("button", name="Approve for me on this dashboard")).to_have_count(0)
