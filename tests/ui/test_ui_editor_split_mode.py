"""UI tests for the Split tab: the canvas and the tile grid side by side."""

import json
import re

import pytest
from panel.tests.util import wait_until

from panel_flowdash.asset_store import REPORT_KIND, AssetModel
from panel_flowdash.auth import resolve_identity
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.split_view import STORAGE_KEY
from tests._helpers.layout import CHART, MAP, ChartView, MapView
from tests._helpers.ui.command_palette import _serve_app
from tests._helpers.ui.editor_split_mode import _editor, _item, _tile
from tests._helpers.ui.shell import _store_with

from .util import DASHBOARD_LOAD_TIMEOUT, center, serve_component, stable_box, wait_for_page

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# Entering the split moves the canvas into a new pane, so a click can reach
# Bokeh as a model it already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


SPLIT_BUTTON = "Show the dataflow beside"


def _expect_edit_view(page, view):
    """Wait for the edit view a page opened with ?edit=true shows once the browser's preferences arrive.

    Until they do, the editor shows Dataflow, so a check made earlier sees the
    view the editor is about to replace; on a busy runner that takes longer
    than the 5 s ``expect`` waits by default.
    """
    tab = page.get_by_role(
        "button", name="Dataflow" if view == "dataflow" else "Layout", exact=True
    )
    expect(tab).to_have_attribute("aria-pressed", "true", timeout=DASHBOARD_LOAD_TIMEOUT)
    gutter = page.locator(".gutter")
    if view == "split":
        expect(gutter).to_be_visible()
    else:
        expect(gutter).to_have_count(0)


def _open_edit_view(page, url, view):
    page.goto(url)
    wait_for_page(page)
    _expect_edit_view(page, view)


def _open_split(page, editor):
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
    page.get_by_role("button", name=SPLIT_BUTTON).click()
    wait_until(lambda: editor._is_split, page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()
    expect(page.locator(".react-flow__node")).to_have_count(len(editor._tile_items))
    expect(page.locator(".muuri-grid-item")).to_have_count(len(editor._grid_ids))


@pytest.mark.parametrize(("width", "direct"), [(760, False), (1440, True), (1920, False)])
def test_edit_opens_at_browser_width(page, width, direct):
    page.set_viewport_size({"width": width, "height": 900})
    store, (plant,) = _store_with("Plant")
    apps = []
    _serve_app(page, store, f"/asset/{plant}" + ("?edit=true" if direct else ""), apps)
    if not direct:
        page.get_by_role("button", name="Edit", exact=True).click()
    picker = page.get_by_role("group", name="Screen size being arranged")
    # Opened with ?edit=true, the grid and its picker show once the browser's preferences arrive.
    expect(picker).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(picker.get_by_role("button", name="Desktop")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_text("Arrange for")).to_have_count(0)
    expect(page.get_by_text("Editing Desktop")).to_have_count(0)
    expect(page.get_by_text("Not on the dashboard")).to_be_hidden()
    expect(page.locator(".react-flow__pane")).to_have_count(int(width >= 1920))
    # Showing the grid must not count as a layout change when undoing the first edit.
    history = apps[0]._editor._history
    assert history.snapshot()[1] == history._saved


def _stored_views(page):
    """The edit views stored under any of the app's split keys, which carry its path."""
    stored = page.evaluate(
        f"Object.entries(localStorage).filter(([k]) => k.startsWith({STORAGE_KEY!r}))"
    )
    return {k: v for _key, raw in stored for k, v in json.loads(raw).get("edit_views", {}).items()}


def test_edit_view_is_remembered_per_dashboard_until_reset(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    store, (plant, sales) = _store_with("Plant", "Sales")
    _serve_app(page, store, f"/asset/{plant}?edit=true", [])
    url = page.url
    _expect_edit_view(page, "layout")
    split = page.get_by_role("button", name=SPLIT_BUTTON)
    expect(split).to_be_enabled()
    split.click()
    _expect_edit_view(page, "split")
    # The choice reaches localStorage in a later message than the split itself.
    wait_until(lambda: _stored_views(page).get(plant) == "split", page)
    _open_edit_view(page, url.replace(plant, sales), "layout")
    expect(split).to_be_enabled()
    _open_edit_view(page, url + "&view=dataflow", "dataflow")
    expect(split).to_be_disabled()
    expect(page.locator(".react-flow__pane")).to_be_visible()
    expect(page).to_have_url(url + "&view=dataflow")
    _open_edit_view(page, url, "split")
    page.get_by_role("button", name="More actions", exact=True).click()
    page.get_by_role("menuitem", name="Reset edit view").click()
    expect(page.locator(".gutter")).to_have_count(0)
    wait_until(lambda: plant not in _stored_views(page), page)
    page.reload()
    wait_for_page(page)
    _expect_edit_view(page, "layout")
    expect(split).to_be_enabled()


def test_wide_report_opens_beside_its_dataflow(page):
    page.set_viewport_size({"width": 2000, "height": 900})
    store, _ = _store_with()
    report = store.create_asset(resolve_identity().user, "Summary", kind=REPORT_KIND)
    _serve_app(page, store, f"/asset/{report.asset_id}?edit=true", [])
    expect(page.locator(".flowdash-report")).to_be_visible()
    expect(page.locator(".gutter")).to_be_visible()
    expect(page.locator(".react-flow__pane")).to_be_visible()


def test_split_shows_canvas_beside_grid(page):
    editor, _ids = _editor()
    _open_split(page, editor)

    canvas = page.locator(".react-flow__pane").bounding_box()
    grid = page.locator(".muuri-grid").bounding_box()
    gutter = page.locator(".gutter").bounding_box()
    assert canvas["x"] + canvas["width"] <= gutter["x"] + 1
    assert grid["x"] >= gutter["x"] + gutter["width"] - 1
    # The palette stays beside the split; at 1280 px the inspector waits folded.
    expect(page.get_by_placeholder("Search components")).to_be_visible()
    expect(page.get_by_role("button", name="Show inspector")).to_be_visible()


def _drag_gutter(page, dx):
    x, y = center(stable_box(page.locator(".gutter"), page))
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx, y, steps=10)
    page.mouse.up()


def test_dataflow_refits_after_dragging_a_node_in_split(page):
    """The remounted canvas centers the graph in the full pane, not the old split."""
    page.set_viewport_size({"width": 1600, "height": 900})
    editor, ids = _editor()
    _open_split(page, editor)
    _drag_gutter(page, 100)
    wait_until(lambda: editor._split_view.preferences.sizes[0] > 55, page)

    nodes = page.locator(".react-flow__node")
    node = page.locator(f".react-flow__node[data-id='{ids[1]}']")
    node.click()
    box = stable_box(node, page)
    page.mouse.move(box["x"] + 40, box["y"] + 12)
    page.mouse.down()
    page.mouse.move(box["x"] + 70, box["y"] + 77, steps=12)
    page.mouse.up()
    wait_until(lambda: node.bounding_box()["y"] > box["y"] + 40, page)
    page.get_by_role("button", name="Dataflow", exact=True).click()
    expect(page.locator(".gutter")).to_have_count(0)
    expect(node).to_have_class(re.compile("selected"))

    def centered():
        pane = page.locator(".react-flow__pane").bounding_box()
        left, right = nodes.first.bounding_box(), nodes.last.bounding_box()
        mid = (left["x"] + right["x"] + right["width"]) / 2
        return abs(mid - center(pane)[0]) < 3

    wait_until(centered, page, timeout=8000)


def test_dragging_the_gutter_resizes_and_remembers_the_sizes(page):
    editor, _ids = _editor()
    _open_split(page, editor)

    before = page.locator(".react-flow__pane").bounding_box()["width"]
    _drag_gutter(page, 120)

    wait_until(lambda: editor._split_view.preferences.sizes[0] > 60, page, timeout=8000)
    wait_until(
        lambda: page.locator(".react-flow__pane").bounding_box()["width"] > before + 100,
        page,
        timeout=8000,
    )
    stored = json.loads(page.evaluate(f"localStorage.getItem({STORAGE_KEY!r})"))
    assert stored["split"] is True
    assert stored["sizes"] == pytest.approx(list(editor._split_view.preferences.sizes))
    assert editor._is_split


def test_stored_split_reopens_on_the_next_visit(page):
    editors = []

    def factory():
        editor, _ids = _editor()
        editors.append(editor)
        return editor

    serve_component(page, factory)
    assert editors[0].mode == "wiring"
    page.evaluate(
        f"localStorage.setItem({STORAGE_KEY!r}, JSON.stringify({{split: true, sizes: [70, 30]}}))"
    )
    page.reload()
    wait_until(lambda: len(editors) == 2 and editors[1]._is_split, page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()
    assert editors[1]._split_view.split.sizes == (70.0, 30.0)


def test_collapsing_the_grid_falls_back_to_dataflow(page):
    editor, _ids = _editor()
    _open_split(page, editor)

    page.locator(".toggle-button-right").click()
    wait_until(lambda: editor.mode == "wiring" and not editor.split, page, timeout=8000)
    expect(page.locator(".gutter")).to_have_count(0)
    expect(page.locator(".react-flow__pane")).to_be_visible()
    expect(page.get_by_role("button", name="Dataflow", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.get_by_role("button", name=SPLIT_BUTTON)).to_be_disabled()


def test_selecting_a_node_outlines_its_tile(page):
    editor, (map_id, chart_id) = _editor()
    _open_split(page, editor)

    page.locator(f".react-flow__node[data-id='{chart_id}']").click()
    wait_until(lambda: editor._flow.selection.get("nodes") == [chart_id], page, timeout=8000)
    expect(_item(page, editor, chart_id)).to_have_class(re.compile("muuri-selected"))
    expect(_item(page, editor, map_id)).not_to_have_class(re.compile("muuri-selected"))


def test_clicking_a_tile_selects_its_node_and_inspects_it(page):
    editor, (map_id, chart_id) = _editor()
    _open_split(page, editor)

    expect(page.get_by_role("button", name="Show inspector")).to_be_visible()
    _tile(page, editor, map_id).click()
    wait_until(lambda: (editor._flow.selection or {}).get("nodes") == [map_id], page, timeout=8000)
    expect(page.locator(f".react-flow__node[data-id='{map_id}']")).to_have_class(
        re.compile(r"\bselected\b")
    )
    expect(_item(page, editor, map_id)).to_have_class(re.compile("muuri-selected"))
    expect(page.locator(".fd-inspector-header")).to_be_visible()
    assert editor._inspector._shown == ("node", map_id)

    _tile(page, editor, chart_id).click()
    wait_until(
        lambda: (editor._flow.selection or {}).get("nodes") == [chart_id], page, timeout=8000
    )
    expect(_item(page, editor, map_id)).not_to_have_class(re.compile("muuri-selected"))


def test_adding_and_removing_shows_on_both_sides(page):
    editor = FlowDash(
        {MAP: MapView, CHART: ChartView}, notifications=False, include_builtin_components=False
    )
    map_id = editor.add_component(MAP)
    _open_split(page, editor)

    page.get_by_placeholder("Search components").fill("chart")
    item = page.locator(".MuiListItemButton-root", has_text="Chart").first
    item.drag_to(page.locator(".react-flow__pane"), target_position={"x": 60, "y": 60})
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=8000)
    expect(page.locator(".react-flow__node")).to_have_count(2)
    expect(page.locator(".muuri-grid-item")).to_have_count(2)

    _tile(page, editor, map_id).click()
    page.locator(".fd-inspector-menu button").first.click()
    page.get_by_role("menuitem", name="Remove from dashboard").click()
    wait_until(lambda: len(editor._tile_items) == 1, page, timeout=8000)
    expect(page.locator(".muuri-grid-item")).to_have_count(1)
    expect(page.locator(".react-flow__node")).to_have_count(1)
    expect(page.locator(f".react-flow__node[data-id='{map_id}']")).to_have_count(0)


def test_s_toggles_the_split_in_edit_mode(page):
    store, (plant,) = _store_with("Plant")
    apps = []
    _serve_app(page, store, f"/asset/{plant}?edit=true", apps)
    # Pressed before the browser's preferences arrive, S would race the view they restore.
    _expect_edit_view(page, "layout")

    page.keyboard.press("s")
    wait_until(lambda: apps[0]._editor._is_split, page, timeout=10000)
    expect(page.locator(".gutter")).to_be_visible()
    page.keyboard.press("s")
    wait_until(lambda: not apps[0]._editor.split, page, timeout=10000)
    expect(page.locator(".gutter")).to_have_count(0)


def test_clicking_a_tile_pans_to_its_off_screen_node(page):
    editor = FlowDash(
        {MAP: MapView, CHART: ChartView}, notifications=False, include_builtin_components=False
    )
    editor.add_component(MAP, position=(0, 0))
    far_id = editor.add_component(CHART, position=(3000, 1500))
    fitted = []
    events = editor._split_view.events
    on_resize = events.on_resize
    events.on_resize = lambda: (on_resize(), fitted.append(True))
    _open_split(page, editor)
    # Opening the split fits the view; zooming in before that fit lands would be undone.
    wait_until(lambda: bool(fitted), page, timeout=8000)
    # Both nodes only fit at a zoom below 1, so this is the fit, not the initial viewport.
    wait_until(
        lambda: 0 < ((editor._flow.viewport or {}).get("zoom") or 1) < 1, page, timeout=8000
    )
    viewport = page.locator(".react-flow__viewport")
    stable_box(viewport, page)
    shown_zoom = viewport.evaluate("el => new DOMMatrix(getComputedStyle(el).transform).a")
    wait_until(
        lambda: ((editor._flow.viewport or {}).get("zoom") or 1) == pytest.approx(shown_zoom), page
    )
    fitted_zoom = (editor._flow.viewport or {}).get("zoom") or 1

    zoom_in = page.locator(".react-flow__controls-zoomin")
    for _ in range(5):
        zoom_in.click()
    pane = page.locator(".react-flow__pane")
    node = page.locator(f".react-flow__node[data-id='{far_id}']")

    def inside():
        p, n = pane.bounding_box(), node.bounding_box()
        cx, cy = n["x"] + n["width"] / 2, n["y"] + n["height"] / 2
        return p["x"] <= cx <= p["x"] + p["width"] and p["y"] <= cy <= p["y"] + p["height"]

    wait_until(lambda: not inside(), page, timeout=8000)
    # Each step zooms by 1.2 from the fitted zoom.
    zoom = fitted_zoom * 1.2**5
    wait_until(
        lambda: (editor._flow.viewport or {}).get("zoom") == pytest.approx(zoom),
        page,
        timeout=8000,
    )
    _tile(page, editor, far_id).click()
    wait_until(inside, page, timeout=8000)
    assert editor._flow.viewport["zoom"] == pytest.approx(zoom)


def test_split_on_report_shows_canvas_resizes_and_collapses(page):
    editor, (map_id, chart_id) = _editor()
    editor.dashboard = AssetModel(
        asset_id="split-report", user_id="test", title="Summary", kind=REPORT_KIND
    )
    editor.set_report(
        {"title": "Summary", "blocks": [{"node": map_id}, {"node": chart_id}]},
        label="Author report",
    )
    serve_component(page, editor)
    page.get_by_role("button", name="Dataflow", exact=True).click()
    expect(page.get_by_role("button", name=SPLIT_BUTTON)).to_be_disabled()

    # Open Report (the Layout tab of a report asset) and toggle Dataflow beside.
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.surface == "report", page, timeout=8000)
    expect(page.locator(".flowdash-report")).to_be_visible()
    split_btn = page.get_by_role("button", name=SPLIT_BUTTON)
    expect(split_btn).to_be_enabled()
    split_btn.click()
    wait_until(lambda: editor._is_split and editor.surface == "report", page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()
    expect(page.locator(".react-flow__node")).to_have_count(2)
    expect(page.locator(".flowdash-report")).to_be_visible()

    canvas = page.locator(".react-flow__pane").bounding_box()
    report = page.locator(".flowdash-report").bounding_box()
    gutter = page.locator(".gutter").bounding_box()
    assert canvas["x"] + canvas["width"] <= gutter["x"] + 1
    assert report["x"] >= gutter["x"] + gutter["width"] - 1

    before = canvas["width"]
    before_pct = editor._split_view.split.sizes[0]
    _drag_gutter(page, 120)
    wait_until(
        lambda: editor._split_view.preferences.sizes[0] > before_pct + 8, page, timeout=8000
    )
    wait_until(
        lambda: page.locator(".react-flow__pane").bounding_box()["width"] > before + 100,
        page,
        timeout=8000,
    )
    # Wait for the browser to apply the stored sizes (and updated expanded_sizes) before collapsing.
    wait_until(
        lambda: (
            (raw := page.evaluate(f"localStorage.getItem({STORAGE_KEY!r})")) is not None
            and json.loads(raw)["sizes"][0] > before_pct + 8
        ),
        page,
        timeout=8000,
    )

    # Collapsing the canvas pane falls back to full-width Report.
    page.locator(".toggle-button-left").click()
    wait_until(lambda: editor.surface == "report" and not editor.split, page, timeout=8000)
    expect(page.locator(".gutter")).to_have_count(0)
    expect(page.locator(".flowdash-report")).to_be_visible()

    # Re-opening split then collapsing the report pane falls back to full-width Dataflow.
    split_btn.click()
    wait_until(lambda: editor._is_split and editor.surface == "report", page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()
    page.locator(".toggle-button-right").click()
    wait_until(
        lambda: editor.surface == "workspace" and editor.mode == "wiring" and not editor.split,
        page,
        timeout=8000,
    )
    expect(page.locator(".gutter")).to_have_count(0)
    expect(page.locator(".react-flow__pane")).to_be_visible()


def test_split_on_report_links_selection_and_scrolls(page):
    page.set_viewport_size({"width": 1440, "height": 700})
    editor, (map_id, chart_id) = _editor()
    editor.dashboard = AssetModel(
        asset_id="split-report-long", user_id="test", title="Long report", kind=REPORT_KIND
    )
    filler = "\n\n".join(f"Paragraph {i}: summary commentary." for i in range(25))
    editor.set_report(
        {
            "title": "Long report",
            "blocks": [
                {"node": map_id},
                {"text": filler},
                {"node": chart_id},
            ],
        },
        label="Author long report",
    )
    editor.param.update(surface="report", split=True)
    serve_component(page, editor)
    expect(page.locator(".gutter")).to_be_visible()
    expect(page.locator(".fd-report-block-node")).to_have_count(2)

    # Selecting the bottom node on the canvas highlights its block and scrolls it into view.
    page.locator(f".react-flow__node[data-id='{chart_id}']").click()
    wait_until(
        lambda: (editor._flow.selection or {}).get("nodes") == [chart_id], page, timeout=8000
    )
    chart_key = editor.report_view._node_key(chart_id)
    chart_block = page.locator(f".fd-report-block-node.{chart_key}")
    expect(chart_block).to_have_class(re.compile(r"\bfd-report-selected\b"))

    def block_in_view():
        scroller = page.locator(".fd-report-scroll").bounding_box()
        box = chart_block.bounding_box()
        return (
            scroller is not None
            and box is not None
            and box["y"] < scroller["y"] + scroller["height"]
            and box["y"] + box["height"] > scroller["y"]
        )

    wait_until(block_in_view, page, timeout=8000)

    # Clicking the first node block in the report selects its node on the canvas.
    map_key = editor.report_view._node_key(map_id)
    map_block = page.locator(f".fd-report-block-node.{map_key}")
    map_block.locator(".fd-report-block-header").scroll_into_view_if_needed()
    map_block.locator(".fd-report-block-header").click()
    wait_until(lambda: (editor._flow.selection or {}).get("nodes") == [map_id], page, timeout=8000)
    expect(page.locator(f".react-flow__node[data-id='{map_id}']")).to_have_class(
        re.compile(r"\bselected\b")
    )
    expect(map_block).to_have_class(re.compile(r"\bfd-report-selected\b"))
    expect(chart_block).not_to_have_class(re.compile(r"\bfd-report-selected\b"))

    # Edit-mode header chips show human node titles, not raw node IDs.
    expect(map_block.locator(".fd-report-name")).to_have_text("Map")
    expect(chart_block.locator(".fd-report-name")).to_have_text("Chart")

    # At 1440 px with a node selected and the inspector open, the report block content stays >= 400 px wide.
    expect(page.locator(".fd-inspector-header")).to_be_visible()
    wait_until(
        lambda: (map_block.locator(".fd-report-node").bounding_box() or {}).get("width", 0) >= 400,
        page,
        timeout=8000,
    )

    page.get_by_role("button", name="Dock at bottom").click()
    handle = page.get_by_role("separator", name="Resize the bottom panel")
    expect(handle).to_be_visible(timeout=8000)

    # Switching Report -> Dataflow -> Report (Layout returns to Report) keeps click-to-select attached.
    page.get_by_role("button", name="Dataflow", exact=True).click()
    wait_until(
        lambda: editor.surface == "workspace" and editor.mode == "wiring", page, timeout=8000
    )
    expect(page.locator(".gutter")).to_have_count(0)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.surface == "report" and editor._is_split, page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()
    chart_block.locator(".fd-report-block-header").scroll_into_view_if_needed()
    chart_block.locator(".fd-report-block-header").click()
    wait_until(
        lambda: (editor._flow.selection or {}).get("nodes") == [chart_id], page, timeout=8000
    )
    expect(chart_block).to_have_class(re.compile(r"\bfd-report-selected\b"))

    expect(handle).to_be_visible()
    expect(page.locator(".fd-inspector-header .fd-panel-header-title")).to_contain_text(
        editor.node_name(chart_id)
    )

    # Closing split clears the selection outline and disables click-to-select in full-width Report edit mode.
    page.get_by_role("button", name=SPLIT_BUTTON).click()
    wait_until(lambda: editor.surface == "report" and not editor.split, page, timeout=8000)
    expect(chart_block).not_to_have_class(re.compile(r"\bfd-report-selected\b"))
    map_block.locator(".fd-report-block-header").scroll_into_view_if_needed()
    map_block.locator(".fd-report-block-header").click()
    page.wait_for_timeout(300)
    expect(map_block).not_to_have_class(re.compile(r"\bfd-report-selected\b"))
    assert (editor._flow.selection or {}).get("nodes") == [chart_id]


def test_split_on_derived_report_links_selection(page):
    page.set_viewport_size({"width": 1440, "height": 700})
    editor, (map_id, chart_id) = _editor()
    editor.param.update(surface="report", split=True)
    serve_component(page, editor)
    expect(page.locator(".gutter")).to_be_visible()
    expect(page.locator(".fd-report-node")).to_have_count(2)
    assert editor.report is None

    page.locator(f".react-flow__node[data-id='{chart_id}']").click()
    wait_until(
        lambda: (editor._flow.selection or {}).get("nodes") == [chart_id], page, timeout=8000
    )
    chart_key = editor.report_view._node_key(chart_id)
    map_key = editor.report_view._node_key(map_id)
    chart_block = page.locator(f".fd-report-block-node.{chart_key}")
    map_block = page.locator(f".fd-report-block-node.{map_key}")
    expect(chart_block).to_have_class(re.compile(r"\bfd-report-selected\b"))
    expect(map_block).not_to_have_class(re.compile(r"\bfd-report-selected\b"))

    map_block.locator(".fd-report-block-header").click()
    wait_until(lambda: (editor._flow.selection or {}).get("nodes") == [map_id], page, timeout=8000)
    assert editor.report is None
    expect(map_block).to_have_class(re.compile(r"\bfd-report-selected\b"))
    expect(chart_block).not_to_have_class(re.compile(r"\bfd-report-selected\b"))

    page.get_by_role("button", name=SPLIT_BUTTON).click()
    wait_until(lambda: editor.surface == "report" and not editor.split, page, timeout=8000)
    expect(map_block).not_to_have_class(re.compile(r"\bfd-report-selected\b"))


def test_split_on_explore_shows_canvas_beside_feed(page):
    editor, _ids = _editor()
    editor.surface = "explore"
    serve_component(page, editor)
    expect(page.locator(".flowdash-explore")).to_be_visible()
    split_btn = page.get_by_role("button", name=SPLIT_BUTTON)
    expect(split_btn).to_be_enabled()
    split_btn.click()
    wait_until(lambda: editor._is_split and editor.surface == "explore", page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()
    canvas = page.locator(".react-flow__pane").bounding_box()
    explore = page.locator(".flowdash-explore").bounding_box()
    gutter = page.locator(".gutter").bounding_box()
    assert canvas["x"] + canvas["width"] <= gutter["x"] + 1
    assert explore["x"] >= gutter["x"] + gutter["width"] - 1
