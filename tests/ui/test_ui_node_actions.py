"""UI tests of node actions a library adds to the node menus, and the provenance chip of a view."""

import pytest
from panel.tests.util import wait_until

from panel_flowdash.editor import FlowDash
from panel_flowdash.node_actions import NodeAction, register_node_action, unregister_node_action
from tests.test_node_actions import Measured
from tests.ui.util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# The inspector swaps in new widgets on every selection, so a click can reach
# Bokeh as a model it already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@pytest.fixture
def ran():
    calls = []
    register_node_action(
        NodeAction(
            "test.save",
            "Save it…",
            run=lambda ctx: calls.append(ctx.node),
            icon="save",
            admin_only=True,
        )
    )
    yield calls
    unregister_node_action("test.save")


def _app(admin: bool, built: dict):
    def app():
        editor = FlowDash(
            {"T/measured": Measured},
            notifications=False,
            authorize_admin=lambda fresh=False: admin,
        )
        editor.add_component("T/measured", instance_id="source", position=(0, 0))
        editor.add_component("Widgets/KPI", instance_id="kpi", position=(320, 0))
        editor.connect("source", "value", "kpi", "value")
        built["editor"] = editor
        return editor

    return app


def _open_menu(page, instance_id):
    page.locator(f".react-flow__node[data-id='{instance_id}']").click()
    expect(page.locator(".fd-inspector-provenance")).to_contain_text("Metric: capacity")
    page.locator(".fd-inspector-menu button, button.fd-inspector-menu").first.click()


def test_an_admin_runs_a_node_action_from_the_sidecar_menu(page, ran):
    built = {}
    serve_component(page, _app(True, built))
    _open_menu(page, "kpi")
    page.get_by_role("menuitem", name="Save it…").click()
    wait_until(lambda: ran == ["kpi"], page, timeout=8000)


def test_others_are_not_offered_an_admin_action(page, ran):
    built = {}
    serve_component(page, _app(False, built))
    _open_menu(page, "kpi")
    expect(page.get_by_role("menuitem", name="Duplicate")).to_be_visible()
    expect(page.get_by_role("menuitem", name="Save it…")).to_have_count(0)


def test_a_view_shows_the_provenance_chip_and_its_detail_while_laid_out(page):
    built = {}
    serve_component(page, _app(False, built))
    page.get_by_role("button", name="Layout").click()
    chip = page.locator(".flowdash-provenance-chip").first
    expect(chip).to_contain_text("Metric: capacity")
    chip.hover()
    expect(page.get_by_role("tooltip")).to_contain_text("Installed capacity")


def _warning_app():
    editor = FlowDash({"T/measured": Measured}, notifications=False)
    editor.add_component("T/measured", instance_id="capped", position=(0, 0))
    editor.add_component("T/measured", instance_id="metric", position=(0, 200))
    editor.add_component("Widgets/KPI", instance_id="cut", position=(320, 0))
    editor.add_component("Widgets/KPI", instance_id="whole", position=(320, 200))
    editor.connect("capped", "value", "cut", "value")
    editor.connect("metric", "value", "whole", "value")
    editor._component_instances["capped"].param.update(label="First 100,000 rows", level="warning")
    editor.editable = False
    return editor


def test_a_view_shows_a_warning_provenance_in_view_mode(page):
    serve_component(page, _warning_app)
    # The capped node's own tile and the KPI it feeds; the metric's tiles show nothing.
    warnings = page.locator(".flowdash-tile .flowdash-provenance-warning")
    expect(warnings).to_have_count(2)
    expect(page.locator(".flowdash-tile .flowdash-provenance-chip")).to_have_count(0)
    note = page.get_by_role("button", name="Warning: First 100,000 rows").first
    expect(note).to_be_visible()
    # Its label is text on the tile, in the warning color, and the icon is not announced.
    label = note.locator(".label")
    expect(label).to_be_visible()
    expect(label).to_have_text("First 100,000 rows")
    assert note.evaluate("el => getComputedStyle(el).color") == note.locator(".mi").evaluate(
        "el => getComputedStyle(el).color"
    )
    expect(note.locator(".mi")).to_have_attribute("aria-hidden", "true")
    box = note.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24
    # Its detail describes it, shown on hover.
    note.hover()
    tooltip = page.get_by_role("tooltip")
    expect(tooltip).to_contain_text("Installed capacity")
    expect(note).to_have_accessible_description("Installed capacity")
    # On a narrow tile only the icon is left.
    tile = page.locator(".flowdash-tile").filter(has=note)
    tile.first.evaluate("el => { el.style.width = '200px' }")
    expect(label).to_be_hidden()
    assert note.bounding_box()["width"] >= 24


def test_a_tap_shows_a_warnings_detail(browser):
    context = browser.new_context(
        viewport={"width": 900, "height": 900}, has_touch=True, is_mobile=True
    )
    page = context.new_page()
    try:
        serve_component(page, _warning_app)
        note = page.get_by_role("button", name="Warning: First 100,000 rows").first
        tooltip = page.get_by_role("tooltip").filter(has_text="Installed capacity")
        expect(tooltip).to_have_count(0)
        note.tap()
        expect(tooltip).to_be_visible()
        expect(note).to_have_attribute("aria-expanded", "true")
        note.tap()
        expect(tooltip).to_be_hidden()
    finally:
        context.close()


def test_a_titled_tile_keeps_its_title_beside_a_warning(page):
    def app():
        editor = _warning_app()
        editor.tile_titles = True
        return editor

    serve_component(page, app)
    note = page.get_by_role("button", name="Warning: First 100,000 rows").last
    expect(note.locator(".label")).to_be_visible()
    tile = page.locator(".flowdash-tile").filter(has=note).last
    title = tile.locator(".flowdash-tile-header h6").first
    expect(title).to_have_text("KPI")
    assert title.bounding_box()["width"] >= 20
