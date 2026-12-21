"""UI test: editing a node's one-line description in the inspector."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash.agent import DashboardOps
from panel_flowdash.editor import FlowDash
from tests._helpers.ui.view_header import COMPONENTS

from .util import serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_inspector_edits_node_description(page):
    editor = FlowDash(COMPONENTS, notifications=False, mode="wiring")
    editor.new_dashboard("Descriptions")
    ops = DashboardOps(editor)
    ops.add_node("Test/picker", name="picker", description="Initial summary")
    serve_component(page, editor)

    # Select the node via the browser
    node = page.locator('.react-flow__node[data-id="picker"]')
    expect(node).to_be_visible(timeout=10000)
    node.click()

    desc_input = page.locator(".fd-inspector-description input")
    expect(desc_input).to_be_visible(timeout=10000)
    expect(desc_input).to_have_value("Initial summary", timeout=10000)

    desc_input.fill("Selects the active unit")
    desc_input.press("Enter")
    wait_until(
        lambda: editor.node_description("picker") == "Selects the active unit",
        page=page,
        timeout=10000,
    )
    assert editor.to_model().items[0].description == "Selects the active unit"
