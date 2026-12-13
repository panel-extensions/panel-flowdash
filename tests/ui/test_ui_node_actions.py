"""UI tests of node actions a library adds to the node menus, and the provenance chip of a view."""

import panel as pn
import param
import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash
from panel_flowdash.node_actions import NodeAction, register_node_action, unregister_node_action
from tests.test_node_actions import Measured
from tests.ui.test_ui_spec_settings import Chart, Rows
from tests.ui.util import serve_component, stable_box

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
    # Its label is text on the tile and the icon is not announced.
    label = note.locator(".label")
    expect(label).to_be_visible()
    expect(label).to_have_text("First 100,000 rows")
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
    tile.first.evaluate("el => { el.style.setProperty('width', '200px', 'important') }")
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
    # The capped node's own tile; the KPI it feeds is never titled.
    title = page.locator(".flowdash-tile-header h6").filter(has_text="Capped")
    expect(title).to_be_visible()
    tile = page.locator(".flowdash-tile").filter(has=title).last
    note = tile.get_by_role("button", name="Warning: First 100,000 rows")
    expect(note.locator(".label")).to_be_visible()
    assert title.bounding_box()["width"] >= 20


# The contrast of an element's text against the background it is drawn on,
# compositing translucent text and backgrounds up through shadow roots.
_CONTRAST = """el => {
  const rgba = (c) => {
    const [r, g, b, a = 1] = c.match(/[\\d.]+/g).map(Number)
    return [r, g, b, a]
  }
  const over = ([r, g, b, a], [R, G, B]) => [r * a + R * (1 - a), g * a + G * (1 - a), b * a + B * (1 - a)]
  const layers = []
  let node = el
  while (node) {
    if (node.nodeType === 1) {
      const bg = rgba(getComputedStyle(node).backgroundColor)
      if (bg[3] > 0) { layers.push(bg) }
      if (bg[3] === 1) { break }
    }
    node = node.parentNode || node.host
  }
  let bg = [255, 255, 255]
  for (const layer of layers.reverse()) { bg = over(layer, bg) }
  const fg = over(rgba(getComputedStyle(el).color), bg)
  const lum = (c) => {
    const [r, g, b] = c.map((v) => {
      v /= 255
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const [hi, lo] = [lum(fg), lum(bg)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}"""


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_a_warnings_label_reads_against_the_tile(page, dark):
    import panel_material_ui as pmui

    serve_component(page, lambda: pmui.Page(main=[_warning_app()], dark_theme=dark))
    note = page.get_by_role("button", name="Warning: First 100,000 rows").first
    label = note.locator(".label")
    expect(label).to_be_visible()
    assert label.evaluate(_CONTRAST) >= 4.5
    # The icon keeps the warning color, which needs 3:1 as a graphic.
    assert note.locator(".mi").evaluate(_CONTRAST) >= 3


def test_a_second_click_closes_a_warning_while_hovering(page):
    serve_component(page, _warning_app)
    note = page.get_by_role("button", name="Warning: First 100,000 rows").first
    tooltip = page.get_by_role("tooltip").filter(has_text="Installed capacity")
    note.hover()
    expect(tooltip).to_be_visible()
    note.click()
    expect(note).to_have_attribute("aria-expanded", "true")
    note.click()
    expect(tooltip).to_be_hidden()
    expect(note).to_have_attribute("aria-expanded", "false")
    # Pinned by a click it stays open once the pointer leaves.
    note.click()
    page.mouse.move(5, 5)
    expect(tooltip).to_be_visible()


def test_opening_a_warning_closes_the_one_open(page):
    serve_component(page, _warning_app)
    notes = page.get_by_role("button", name="Warning: First 100,000 rows")
    expect(notes).to_have_count(2)
    first, second = notes.nth(0), notes.nth(1)
    first.click()
    expect(first).to_have_attribute("aria-expanded", "true")
    # Keyboard focus opens the next one, which closes the pinned one.
    second.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(second).to_have_attribute("aria-expanded", "true")
    expect(first).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_role("tooltip").filter(has_text="Installed capacity")).to_have_count(1)


class _Capped(Measured):
    label = param.String(default="First 100,000 rows")

    level = param.String(default="warning", allow_None=True)


def test_escape_closes_a_pinned_warning_and_stays_in_edit_mode(page):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [AssetItem(instance_id="capped", component_id="T/capped", x=0, y=0)]
    store.save_asset(model)
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components({"T/capped": _Capped}), store=store, notifications=False
        )
        apps.append(app)
        return app

    routes = {"/": factory, "/asset/[^/]+": factory}
    serve_component(page, routes, suffix=f"/asset/{model.asset_id}?edit=true")
    page.get_by_role("button", name="Done").wait_for()
    page.get_by_role("button", name="Layout").click()
    page.locator(".flowdash-tile").first.get_by_text("measured").click()
    editor = apps[0]._editor
    wait_until(lambda: editor._flow.selection["nodes"] == ["capped"], page, timeout=10000)
    note = page.get_by_role("button", name="Warning: First 100,000 rows").first
    tooltip = page.get_by_role("tooltip").filter(has_text="Installed capacity")
    note.click()
    expect(tooltip).to_be_visible()
    # Escape closes it with the focus elsewhere too, and goes no further.
    note.evaluate("el => el.blur()")
    page.keyboard.press("Escape")
    expect(tooltip).to_be_hidden()
    page.wait_for_timeout(500)
    assert "edit=true" in page.url and editor.editable
    assert editor._flow.selection["nodes"] == ["capped"]
    # With no note open Escape clears the selection as before.
    page.keyboard.press("Escape")
    wait_until(lambda: editor._flow.selection["nodes"] == [], page, timeout=10000)


@register(page=False, component=True, title="Queried chart", config=["spec"], extensions=["vega"])
class QueriedChart(Chart):
    """A chart of its own query's numbers, with no label while a changed spec reruns, as a failing draft has none."""

    rerunning = param.Boolean(default=False, precedence=-1)

    def __flowdash_provenance__(self):
        if self.rerunning:
            return None
        return {
            "label": "Custom query",
            "detail": "Computed by this node's query.",
            "kind": "ad hoc",
        }


# Records the top of *el* every frame, until window.__stopTops is set.
_RECORD_TOPS = """el => {
  window.__tops = []
  window.__stopTops = false
  const tick = () => {
    window.__tops.push(el.isConnected ? el.getBoundingClientRect().top : null)
    if (!window.__stopTops) { requestAnimationFrame(tick) }
  }
  tick()
}"""


@pytest.mark.parametrize(
    "unlabelled", [False, True], ids=["label-kept", "label-gone-while-rerunning"]
)
def test_editing_a_spec_does_not_move_the_sidecar_below_the_provenance_chip(page, unlabelled):
    built = {}

    def app():
        editor = FlowDash(
            {"T/rows": Rows, "T/chart": QueriedChart},
            notifications=False,
            include_builtin_components=False,
        )
        rows = editor.add_component("T/rows", instance_id="rows", position=(0, 0))
        chart = editor.add_component("T/chart", instance_id="chart", position=(320, 0))
        editor.connect(rows, "data", chart, "data")
        instance = editor._component_instances[chart]
        doc = pn.state.curdoc

        def finished():
            instance.rerunning = False
            built["reruns"] = built.get("reruns", 0) + 1
            editor.refresh_provenance([chart])

        def rerun(_event):
            # As a query rerun in the background, which labels its result anew when it lands,
            # and has no label meanwhile if *unlabelled*.
            instance.rerunning = unlabelled
            editor.refresh_provenance([chart])
            doc.add_timeout_callback(finished, 600)

        instance.param.watch(rerun, "spec")
        built["editor"] = editor
        return editor

    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, app)
    editor = built["editor"]
    page.locator(".react-flow__node[data-id='chart']").click()
    wait_until(lambda: editor._flow.selection.get("nodes") == ["chart"], page, timeout=15000)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=15000)
    sidecar = page.locator(".fd-sidecar")
    sidecar.get_by_role("tab", name="Spec", exact=True).click(timeout=15000)
    chip = page.locator(".fd-inspector-provenance .flowdash-provenance-chip")
    expect(chip).to_contain_text("Custom query", timeout=15000)
    panel = page.locator(".fd-spec-tab .fd-code-panel")
    expect(panel).to_be_visible(timeout=15000)
    tabs = sidecar.get_by_role("tablist").first
    stable_box(tabs, page)
    tabs.evaluate(_RECORD_TOPS)
    chip.evaluate("el => { window.__chip = el }")
    title = panel.get_by_role("textbox", name="Title", exact=True)
    title.fill("Capacity by year")
    title.press("Enter")
    wait_until(lambda: built.get("reruns") == 1, page, timeout=15000)
    expect(chip).to_contain_text("Custom query")
    page.wait_for_timeout(300)
    tops = page.evaluate("() => { window.__stopTops = true; return window.__tops }")
    assert None not in tops
    assert max(tops) - min(tops) < 1, f"the tabs moved: {sorted(set(tops))}"
    # The chip is the one shown before, not one rebuilt on each refresh.
    assert page.evaluate("() => window.__chip.isConnected")
