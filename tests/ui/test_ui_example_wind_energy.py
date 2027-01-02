"""UI tests for the wind energy example: its seeded dashboards open and respond."""

import importlib
import os
import re

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.auto_layout import TILE_GUTTER
from panel_flowdash.namespaces import forget_directory, import_directory
from panel_flowdash.registry import build_registry
from tests._helpers.ui.wind_energy import EXAMPLE, EXAMPLE_LOAD_TIMEOUT

from .util import (
    choose_dataflow,
    goto_served,
    serve_module_app,
    stable_box,
    stable_boxes,
    tile_sizes_match,
)

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect


pytestmark = [
    pytest.mark.ui,
    pytest.mark.xdist_group("example_wind_energy"),
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "turbines.csv.gz").exists(), reason="Example data not available."
    ),
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
    pytest.mark.filterwarnings("ignore:reference already known"),
]


@pytest.fixture(scope="module")
def _wind_server(tmp_path_factory):
    """Load the wind energy example and serve it once for all tests in this module."""
    tmp_dir = tmp_path_factory.mktemp("wind_energy")
    prev_db = os.environ.get("WIND_ENERGY_DB")
    os.environ["WIND_ENERGY_DB"] = str(tmp_dir / "dashboards.db")
    forget_directory(EXAMPLE)
    try:
        project = import_directory(EXAMPLE)
        project.store.close()
        registry = build_registry(EXAMPLE)

        wind_data = importlib.import_module(f"{project.__name__}.Sources._data")

        wind_data.load_turbines()
        population_df = wind_data._read_population()
        owner = resolve_identity().user
        apps: list[FlowDashApp] = []

        def factory():
            # Re-register extensions and warm cached CSVs after per-test cleanup fixtures.
            pn.extension("tabulator", "vega", "deckgl")
            pn.state.cache["wind_energy_population"] = population_df
            args = pn.state.session_args
            asset_id = args.get("asset", [b"wind-overview"])[0].decode()
            store = MemoryAssetStore()
            project.seed_dashboards(store, owner)
            app = FlowDashApp(
                registry=registry,
                store=store,
                home_dashboard=asset_id,
                notifications=False,
                propagate_failures=project.propagate_failures,
                settings_class=project.settings_class,
                editor_options=project.editor_options,
                page_options=project.page_options,
            )
            apps.append(app)
            return app

        routes = {"/": factory, "/asset/[^/]+": factory}
        with serve_module_app(routes) as base_url:
            yield base_url, apps
    finally:
        if prev_db is None:
            os.environ.pop("WIND_ENERGY_DB", None)
        else:
            os.environ["WIND_ENERGY_DB"] = prev_db
        forget_directory(EXAMPLE)


@pytest.fixture
def serve_example(page, _wind_server):
    base_url, apps = _wind_server

    def serve(asset_id, edit=False):
        apps.clear()
        suffix = f"/asset/{asset_id}?edit=true" if edit else f"/?asset={asset_id}"
        goto_served(page, base_url, suffix=suffix)
        return apps[-1]

    return serve


def test_overview_shows_kpis_and_the_largest_projects(page, serve_example):
    serve_example("wind-overview")

    def shown(text):
        # Until the canvas shows compact node cards, the hidden canvas holds a copy of each view.
        return page.get_by_text(text, exact=True).filter(visible=True).first

    # The tiles show as their own views render, not all at once.
    for text in ["Installed capacity", "71,790", "138.2 GW", "Largest projects", "Western Spirit"]:
        expect(shown(text)).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)


def test_deep_dive_waits_for_a_project_then_shows_it(page, serve_example):
    serve_example("wind-state-deep-dive")

    placeholder = page.get_by_text("Pick a project in the sidebar to see its turbines")
    expect(placeholder).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)

    project = page.get_by_placeholder("Type a project name")
    project.click()
    project.fill("Roscoe")
    page.get_by_role("option").first.click()

    expect(placeholder).to_be_hidden()
    expect(page.get_by_text("Fisher County, TX")).to_be_visible()


def _overlap(a, b):
    """The height of the overlap of two boxes, 0 when they don't intersect."""
    if a["x"] >= b["x"] + b["width"] or b["x"] >= a["x"] + a["width"]:
        return 0
    return max(0, min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"]))


@pytest.mark.parametrize("width", [1440, 900])
def test_controls_bar_holds_the_state_select_above_the_tiles(page, serve_example, width):
    page.set_viewport_size({"width": width, "height": 900})
    serve_example("wind-data-quality")

    gate = page.get_by_text("Gate status", exact=True).filter(visible=True).first
    expect(gate).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)

    bar, select, tile = stable_boxes(
        [
            page.locator(".fd-controls-bar"),
            page.locator(".MuiFormControl-root").filter(has_text="State").first,
            gate,
        ],
        page,
    )

    # A small select, which still holds its floating label inside the bar.
    assert select["height"] >= 30
    assert bar["y"] <= select["y"]
    assert select["y"] + select["height"] <= bar["y"] + bar["height"]
    assert bar["y"] + bar["height"] <= tile["y"]
    # The top bar, a gutter and one row of small inputs leave the tiles close to the top.
    tiles = page.locator(".flowdash-tile").filter(visible=True)
    assert min(tiles.nth(i).bounding_box()["y"] for i in range(tiles.count())) <= (
        130 + TILE_GUTTER
    )


def _bar_button(page, label):
    """The first shown button whose text, after any icon ligature, ends in *label*."""
    pattern = re.compile(rf"(^|[a-z_ ]){re.escape(label)}$")
    return page.locator("button").filter(has_text=pattern).filter(visible=True).first


def test_view_actions_lead_with_ask_and_edit_without_output_switch(page, serve_example):
    serve_example("wind-data-quality")
    expect(_bar_button(page, "Ask")).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)
    expect(page.locator(".fd-output-switch")).to_have_count(0)

    boxes = stable_boxes(
        [_bar_button(page, label) for label in ["Ask", "Edit", "more_vert"]],
        page,
    )
    lefts = [box["x"] for box in boxes]
    assert lefts == sorted(lefts)
    # All in the dashboard bar, on one line at this width.
    assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) < 8
    # Sharing changes who may open the dashboard, so it is an edit action.
    expect(_bar_button(page, "Share")).to_have_count(0)


# The box of the nearest ancestor of an element that scrolls, across shadow roots.
_SCROLL_REGION = """
(el) => {
  let node = el.parentElement || el.getRootNode().host
  while (node) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) {
      return node.getBoundingClientRect().toJSON()
    }
    node = node.parentElement || node.getRootNode().host
  }
  return null
}
"""


@pytest.mark.parametrize("height", [900, 768])
def test_palette_hint_never_covers_an_entry(page, serve_example, height):
    page.set_viewport_size({"width": 1440, "height": height})
    serve_example("wind-data-quality", edit=True)
    choose_dataflow(page, timeout=EXAMPLE_LOAD_TIMEOUT)
    search = page.get_by_placeholder("Search components")
    expect(search).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)

    hint_loc = page.locator(".MuiPaper-root").filter(has_text="Drag onto the canvas")
    for query in ("", "map"):
        search.fill(query)
        if query:
            expect(page.get_by_text("Data Table", exact=True)).to_have_count(0)
        else:
            expect(page.get_by_text("Data Table", exact=True).first).to_be_visible()

        # The hint's text can render after the list, shrinking the list's region and
        # leaving an entry scrolled to before it below the region's end.
        last = page.locator(".MuiListItemButton-root").last
        last.scroll_into_view_if_needed()
        hint, box = stable_boxes([hint_loc, last], page)
        region = last.evaluate(_SCROLL_REGION)
        # Entries scroll in a region of their own, which ends above the hint.
        assert region is not None, (height, query)
        assert _overlap(region, hint) == 0, (height, query)
        # Within a pixel, as scrolling to the end lands on a fractional offset.
        assert box["y"] >= region["y"] - 1, (height, query)
        assert box["y"] + box["height"] <= min(region["y"] + region["height"], hint["y"]) + 1, (
            height,
            query,
        )


def _tile_by_id(page, editor, instance_id):
    key = next(
        c
        for c in editor._inspect_tiles[instance_id].css_classes
        if c.startswith("flowdash-tile-key-")
    )
    return page.locator(".muuri-grid-item").filter(has=page.locator(f".{key}"))


def _edit_layout(page, editor):
    wait_until(lambda: editor.editable, page, timeout=EXAMPLE_LOAD_TIMEOUT)
    if editor.mode != "dashboard":
        page.get_by_role("button", name="Layout").click(timeout=EXAMPLE_LOAD_TIMEOUT)
    wait_until(
        lambda: editor.mode == "dashboard" and editor._tile_grid.editable,
        page,
        timeout=EXAMPLE_LOAD_TIMEOUT,
    )


def test_tiles_keep_their_sizes_after_a_top_bar_move_its_undo_and_a_reorder(page, serve_example):
    page.set_viewport_size({"width": 1600, "height": 1000})
    app = serve_example("wind-overview", edit=True)
    editor = app._editor
    _edit_layout(page, editor)
    expect(page.locator(".muuri-grid-item").filter(visible=True).first).to_be_visible(
        timeout=EXAMPLE_LOAD_TIMEOUT
    )
    sizes = {e["instance_id"]: (e["width"], e["height"]) for e in editor.layout if "width" in e}
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=EXAMPLE_LOAD_TIMEOUT)

    _tile_by_id(page, editor, "kpi_capacity").click()
    wait_until(lambda: editor._inspector._shown == ("node", "kpi_capacity"), page, timeout=8000)
    move_btn = page.get_by_text("Move to top bar").first
    # The inspector draws the node's actions after Python shows it, late on a busy machine.
    expect(move_btn).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)
    stable_box(move_btn, page)
    move_btn.click()
    wait_until(lambda: "kpi_capacity" not in editor._grid_ids, page, timeout=20000)
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=20000)

    # Undo puts the tile back in the middle of the grid, and redo takes it out again.
    page.evaluate("document.activeElement?.blur()")
    page.keyboard.press("ControlOrMeta+z")
    wait_until(lambda: "kpi_capacity" in editor._grid_ids, page, timeout=20000)
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=20000)
    page.keyboard.press("ControlOrMeta+Shift+z")
    wait_until(lambda: "kpi_capacity" not in editor._grid_ids, page, timeout=20000)
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=20000)

    # A reorder in the browser sends the sizes the grid draws back to the editor.
    year = _tile_by_id(page, editor, "kpi_year")
    year.hover()
    handle = stable_box(year.locator(".muuri-handle.drag"), page)
    first = stable_box(page.locator(".muuri-grid-item").filter(visible=True).first, page)
    page.mouse.move(handle["x"] + 4, handle["y"] + 4)
    page.mouse.down()
    for k in range(1, 21):
        x = handle["x"] + (first["x"] + 10 - handle["x"]) * k / 20
        y = handle["y"] + (first["y"] + 20 - handle["y"]) * k / 20
        page.mouse.move(x, y)
        page.wait_for_timeout(20)
    page.mouse.up()
    page.wait_for_timeout(500)
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=20000)
    after = {e["instance_id"]: (e["width"], e["height"]) for e in editor.layout if "width" in e}
    assert {iid: after[iid] for iid in sizes if iid in after} == {
        iid: size for iid, size in sizes.items() if iid in after
    }


# The on-screen rectangles of the visible tiles of the grid.
_TILE_RECTS = """() => {
  const out = []
  const walk = (root) => root.querySelectorAll("*").forEach((el) => {
    if (el.classList?.contains("muuri-grid-item")) {
      const r = el.getBoundingClientRect()
      if (r.width > 0 && r.height > 0 && getComputedStyle(el).display !== "none") {
        out.push([r.left, r.top, r.right, r.bottom])
      }
    }
    if (el.shadowRoot) walk(el.shadowRoot)
  })
  walk(document)
  return out
}"""


def _tiles_overlap(page) -> bool:
    rects = page.evaluate(_TILE_RECTS)
    return any(
        a[0] < b[2] - 1 and b[0] < a[2] - 1 and a[1] < b[3] - 1 and b[1] < a[3] - 1
        for i, a in enumerate(rects)
        for b in rects[i + 1 :]
    )


def test_moving_a_tile_from_the_middle_of_a_row_leaves_no_overlap(page, serve_example):
    page.set_viewport_size({"width": 1600, "height": 1000})
    app = serve_example("wind-data-quality", edit=True)
    editor = app._editor
    _edit_layout(page, editor)
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=EXAMPLE_LOAD_TIMEOUT)
    wait_until(lambda: not _tiles_overlap(page), page, timeout=8000)

    _tile_by_id(page, editor, "kpi_checked").click()
    wait_until(lambda: editor._inspector._shown == ("node", "kpi_checked"), page, timeout=8000)
    move_btn = page.get_by_text("Move to top bar").first
    # The inspector draws the node's actions after Python shows it, late on a busy machine.
    expect(move_btn).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)
    stable_box(move_btn, page)
    move_btn.click()
    wait_until(lambda: "kpi_checked" not in editor._grid_ids, page, timeout=20000)
    wait_until(lambda: tile_sizes_match(page, editor), page, timeout=20000)
    wait_until(lambda: not _tiles_overlap(page), page, timeout=8000)


# Sums all layout shifts without input (an upper bound on CLS).
_LAYOUT_SHIFTS = """
window.layoutShift = 0
new PerformanceObserver((list) => {
  for (const entry of list.getEntries()) {
    if (!entry.hadRecentInput) window.layoutShift += entry.value
  }
}).observe({type: 'layout-shift', buffered: true})
"""


def test_the_overview_loads_without_moving_its_tiles(new_context, browser_name, _wind_server):
    """The loading tiles take the boxes of the views that replace them.

    The test builds its own context without the usual routes, since routing
    turns the browser's cache off and the stylesheets each view links would
    then arrive late and lay the grid out twice, which a user never sees. It
    blocks the CARTO basemaps instead, so the map shows no tiles.
    """
    if browser_name != "chromium":
        pytest.skip("Layout shifts are only reported by Chromium.")
    base_url, apps = _wind_server
    apps.clear()
    context = new_context(viewport={"width": 1440, "height": 1050})
    page = context.new_page()
    cdp = context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.setBlockedURLs", {"urls": ["*cartocdn.com*"]})
    page.add_init_script(_LAYOUT_SHIFTS)

    goto_served(page, base_url, suffix="/?asset=wind-overview", wait=False)

    shown = page.locator(".vega-embed svg.marks").filter(visible=True)
    expect(shown).to_have_count(2, timeout=EXAMPLE_LOAD_TIMEOUT)
    expect(
        page.get_by_text("Western Spirit", exact=True).filter(visible=True).first
    ).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)
    # The slider's label gets its value last, and the controls row may wrap it.
    expect(
        page.get_by_text(re.compile(r"Commissioned: \d")).filter(visible=True).first
    ).to_be_visible(timeout=EXAMPLE_LOAD_TIMEOUT)
    page.wait_for_function(
        "window.Bokeh?.documents?.[0]?.is_idle === true", timeout=EXAMPLE_LOAD_TIMEOUT
    )
    expect(page.locator(".MuiSkeleton-root").filter(visible=True)).to_have_count(
        0, timeout=EXAMPLE_LOAD_TIMEOUT
    )

    # Shifts are reported after the frame they happen in.
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    shift = page.evaluate("window.layoutShift")
    assert shift < 0.1, f"the page moved by {shift:.3f} while it loaded"
