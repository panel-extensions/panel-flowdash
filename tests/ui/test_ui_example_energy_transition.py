"""UI tests for the energy transition example: the overview opens, follows its controls and reads as a report."""

import itertools
import os
import re
from itertools import pairwise
from pathlib import Path

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.namespaces import forget_directory, import_directory
from panel_flowdash.registry import build_registry
from panel_flowdash.ui.tile_layout import TILE_GUTTER

from .util import (
    PatchRecorder,
    choose_dataflow,
    goto_served,
    past_right_edge,
    serve_module_app,
    wait_for_stylesheets,
)

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

EXAMPLE = Path(__file__).parents[2] / "examples" / "energy_transition"
LOAD_TIMEOUT = 45000

pytestmark = [
    pytest.mark.ui,
    pytest.mark.xdist_group("example_energy_transition"),
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "countries.csv.gz").exists(), reason="Example data not available."
    ),
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
    pytest.mark.filterwarnings("ignore:reference already known"),
]


#: The `load_hold_deadline` a test can pick with `serve_example(hold=...)`.
_HOLDS = {"none": None, "zero": 0}


@pytest.fixture(scope="module")
def _energy_server(tmp_path_factory):
    """Load the energy transition example once and serve its dashboards from one server."""
    tmp_dir = tmp_path_factory.mktemp("energy_transition")
    prev_db = os.environ.get("ENERGY_DB")
    os.environ["ENERGY_DB"] = str(tmp_dir / "dashboards.db")
    forget_directory(EXAMPLE)
    try:
        project = import_directory(EXAMPLE)
        project.store.close()
        owner = resolve_identity().user
        registry = build_registry(EXAMPLE)

        def factory():
            pn.extension("tabulator", "vega")
            args = pn.state.session_args
            asset_id = args.get("asset", [b"energy-overview"])[0].decode()
            dark = args.get("dark", [b"0"])[0].decode() == "1"
            hold = args.get("hold", [b"default"])[0].decode()
            options = {} if hold == "default" else {"load_hold_deadline": _HOLDS[hold]}
            store = MemoryAssetStore()
            project.seed_dashboards(store, owner)
            return FlowDashApp(
                registry=registry,
                store=store,
                home_dashboard=asset_id,
                notifications=False,
                editor_options=project.editor_options,
                page_options={**project.page_options, "dark_theme": dark},
                **options,
            )

        routes = {"/": factory, "/asset/[^/]+": factory}
        with serve_module_app(routes) as base_url:
            yield base_url
    finally:
        if prev_db is None:
            os.environ.pop("ENERGY_DB", None)
        else:
            os.environ["ENERGY_DB"] = prev_db
        forget_directory(EXAMPLE)


@pytest.fixture
def serve_example(page, _energy_server):
    def serve(asset_id, dark=False, edit=False, hold="default"):
        dark_arg = "1" if dark else "0"
        hold_arg = "" if hold == "default" else f"&hold={hold}"
        if edit:
            suffix = f"/asset/{asset_id}?edit=true&dark={dark_arg}{hold_arg}"
        else:
            suffix = f"/?asset={asset_id}&dark={dark_arg}{hold_arg}"
        goto_served(page, _energy_server, suffix=suffix)

    return serve


def shown(page, text):
    return page.get_by_text(text, exact=True).filter(visible=True).first


def test_overview_kpis_follow_the_year_slider(page, serve_example):
    serve_example("energy-overview")

    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    expect(shown(page, "CO₂ per person, 2023, highest first")).to_be_visible()

    slider = page.get_by_role("slider").filter(visible=True).first
    slider.focus()
    slider.press("ArrowLeft")

    expect(shown(page, "36,460 Mt")).to_be_visible(timeout=15000)
    expect(shown(page, "CO₂ per person, 2022, highest first")).to_be_visible()


def test_overview_report_fills_its_prose_from_the_tables(page, serve_example):
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)

    # Opening the embedded authored report from the overflow menu promotes it into a report asset.
    page.get_by_role("button", name="More actions").first.click()
    page.get_by_role("menuitem", name="Report", exact=True).click()

    # Promoting the report saves it and loads its page, which runs every query of
    # the report, so it gets as long as the first page load.
    expect(page.locator(".flowdash-report")).to_be_visible(timeout=LOAD_TIMEOUT)
    expect(page.get_by_text("United States", exact=True).filter(visible=True).first).to_be_visible(
        timeout=LOAD_TIMEOUT
    )
    report = page.locator(".flowdash-report")
    expect(report.get_by_text("37,048 Mt of CO₂")).to_be_visible(timeout=LOAD_TIMEOUT)
    expect(page.get_by_text("{{", exact=False).filter(visible=True)).to_have_count(0)


# The KPI labels whose text does not fit, and the boxes of the KPI tiles.
_KPI_TILES = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const labels = roots.flatMap((r) => [...r.querySelectorAll(".fd-kpi-label")])
  return labels.map((label) => ({
    text: label.textContent,
    clipped: label.scrollWidth > label.clientWidth + 1 || label.scrollHeight > label.clientHeight + 1,
  }))
}"""


def test_overview_kpis_fit_a_phone_and_a_tablet(page, serve_example):
    tiles = page.locator(".flowdash-tile").filter(visible=True)

    def check_width(width: int):
        # Two KPIs to a row in the narrow band, each inside the window with the grid's gutter.
        wait_until(lambda: past_right_edge(page, ["tabulator"]) == [], page)

        def first_two_share_a_row():
            a, b = tiles.nth(0).bounding_box(), tiles.nth(1).bounding_box()
            return a is not None and b is not None and a["y"] == b["y"] and b["x"] > a["x"]

        # The grid animates tiles into place after the sidebar settles.
        wait_until(first_two_share_a_row, page)

        def kpis_inside_the_window():
            boxes = [tiles.nth(i).bounding_box() for i in range(4)]
            return all(box is not None and box["x"] + box["width"] <= width - 8 for box in boxes)

        # Under load the grid can still be moving the tiles when they first share a row.
        wait_until(kpis_inside_the_window, page)
        for i in range(4):
            # A band too narrow for a KPI's 150 px min_size wraps the row rather than squeeze it.
            assert tiles.nth(i).bounding_box()["width"] >= 150, width
        assert [k["text"] for k in page.evaluate(_KPI_TILES) if k["clipped"]] == [], width

    # Cold-load the narrowest and widest band edges; resize across the widths in between.
    page.set_viewport_size({"width": 390, "height": 844})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    check_width(390)
    for width in (700, 767, 768, 800, 850, 899):
        page.set_viewport_size({"width": width, "height": 844})
        check_width(width)
    page.set_viewport_size({"width": 900, "height": 844})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    check_width(900)


# Where the provenance and filter notes overlap a KPI's label or a picker's label.
_NOTE_OVERLAPS = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const all = roots.flatMap((r) => [...r.querySelectorAll("*")])
  const has = (el, ...names) => names.some((name) => el.classList && el.classList.contains(name))
  const chips = all.filter((el) => has(el, "flowdash-provenance-chip", "flowdash-tile-filter-chip"))
  const labels = all.filter((el) => has(el, "fd-kpi-label", "MuiInputLabel-root"))
  const overlaps = []
  for (const chip of chips) {
    const a = chip.getBoundingClientRect()
    if (!a.width) continue
    for (const label of labels) {
      const b = label.getBoundingClientRect()
      if (b.width && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) {
        overlaps.push(label.textContent)
      }
    }
  }
  return {chips: chips.filter((c) => c.getBoundingClientRect().width).length, overlaps}
}"""


def test_provenance_notes_leave_kpi_and_picker_labels_clear_in_edit_mode(page, serve_example):
    page.set_viewport_size({"width": 1280, "height": 900})
    serve_example("country-profile")
    page.locator(".flowdash-tile").filter(visible=True).first.wait_for(timeout=LOAD_TIMEOUT)
    page.get_by_role("button", name="Edit").first.click()
    page.get_by_role("button", name="Layout").first.click()
    # Edit mode renders every tile of the example again before the chips show.
    expect(page.locator(".flowdash-provenance-chip").filter(visible=True).first).to_be_visible(
        timeout=LOAD_TIMEOUT
    )
    wait_for_stylesheets(page)
    # The KPIs and the country picker each show where their numbers come from; wait for
    # the tile grid's edit-mode reflow to settle before reading bounding boxes.
    wait_until(lambda: page.evaluate(_NOTE_OVERLAPS)["chips"] >= 4, page)
    try:
        wait_until(lambda: page.evaluate(_NOTE_OVERLAPS)["overlaps"] == [], page, timeout=5000)
    except TimeoutError:
        pass
    assert page.evaluate(_NOTE_OVERLAPS)["overlaps"] == []


# Per untitled tile with notes and a heading of its own: how far below the tile's top the
# heading starts, the heading lines the notes overlap, and how far the heading's content box
# reaches under the notes beside it (it should keep their corner free, so that a longer
# heading wraps rather than running under them).
_HEADING_NOTES = """() => {
  const deep = (root) => {
    const found = []
    const walk = (node) => {
      for (const el of node.querySelectorAll("*")) {
        found.push(el)
        if (el.shadowRoot) walk(el.shadowRoot)
      }
    }
    walk(root.shadowRoot || root)
    return found
  }
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const tiles = roots.flatMap((r) => [...r.querySelectorAll(".flowdash-tile-notes-float.flowdash-tile-noted")])
  const has = (el, ...names) => names.some((name) => el.classList && el.classList.contains(name))
  const shown = (el) => el.getBoundingClientRect().width > 0
  const result = []
  for (const tile of tiles) {
    const inside = deep(tile)
    const notes = inside.filter((el) => shown(el) && has(
      el, "flowdash-tile-filter-chip", "flowdash-tile-filter-hint",
      "flowdash-provenance-chip", "flowdash-provenance-warning"))
    const heading = inside.find((el) => shown(el) && has(el, "flowdash-view-heading"))
    if (!notes.length || !heading) continue
    const lines = deep(heading).filter((el) => shown(el) && has(el, "MuiTypography-root"))
    const overlaps = []
    for (const note of notes) {
      const a = note.getBoundingClientRect()
      for (const line of lines) {
        const range = document.createRange()
        range.selectNodeContents(line)
        const b = range.getBoundingClientRect()
        if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) {
          overlaps.push(line.textContent)
        }
      }
    }
    const box = heading.getBoundingClientRect()
    const contentRight = box.right - parseFloat(getComputedStyle(heading).paddingRight)
    const beside = notes.map((note) => note.getBoundingClientRect())
      .filter((r) => r.top < box.bottom && box.top < r.bottom)
    const under = beside.length ? contentRight - Math.min(...beside.map((r) => r.left)) : 0
    const top = tile.getBoundingClientRect().top
    result.push({
      heading: lines.map((line) => line.textContent).join(" / "),
      band: Math.round(box.top - top),
      overlaps,
      under: Math.round(under),
    })
  }
  return result
}"""


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("asset_id", ["energy-overview", "country-profile"])
def test_notes_sit_beside_a_views_own_heading(page, serve_example, asset_id, width, dark):
    page.set_viewport_size({"width": width, "height": 900})
    serve_example(asset_id, dark=dark)
    page.locator(".flowdash-tile-noted").filter(visible=True).first.wait_for(timeout=LOAD_TIMEOUT)
    wait_until(lambda: len(page.evaluate(_HEADING_NOTES)) >= 2, page)

    def notes_settled():
        tiles = page.evaluate(_HEADING_NOTES)
        return len(tiles) >= 2 and all(
            t["band"] <= 16 and not t["overlaps"] and t["under"] <= 1 for t in tiles
        )

    try:
        wait_until(notes_settled, page, timeout=5000)
    except TimeoutError:
        pass
    tiles = page.evaluate(_HEADING_NOTES)
    # The heading starts at the top of the tile, as on a tile without notes, not below a band.
    assert [t["heading"] for t in tiles if t["band"] > 16] == []
    assert [t["overlaps"] for t in tiles if t["overlaps"]] == []
    assert [t["heading"] for t in tiles if t["under"] > 1] == []


def test_controls_follow_the_dashboard_switcher(page, serve_example):
    page.set_viewport_size({"width": 1400, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)

    # Each swap empties the controls bar and fills it again with the editor on the page.
    controls = {"Country Profile": "Country", "Global Overview": "Metric"}
    current = "Global Overview"
    for target in ["Country Profile", "Global Overview"] * 2:
        page.get_by_role("button", name=current, exact=True).click()
        page.get_by_role("menuitem", name=target).click()
        # Each swap loads a whole dashboard, as long as the first load can take.
        expect(page.get_by_role("button", name=target, exact=True)).to_be_visible(
            timeout=LOAD_TIMEOUT
        )
        bar = page.locator(".fd-controls-bar")
        expect(bar.get_by_role("combobox", name=controls[target])).to_be_visible(
            timeout=LOAD_TIMEOUT
        )
        # The controls sit above the tiles, so no panel takes width from the grid.
        expect(page.locator(".fd-controls-panel").filter(visible=True)).to_have_count(0)
        current = target
    assert errors == []


@pytest.mark.parametrize(
    ("hold", "edit", "view_attr", "margin"),
    [
        ("none", False, "children", [12, 12, 12, 12]),
        ("zero", False, "object", None),
        ("default", True, "children", [30, 12, 12, 12]),
    ],
    ids=["loaded-then-shown", "adopted-while-loading", "edit-mode"],
)
def test_a_tile_shows_its_view_and_its_padding_in_one_message(
    page, serve_example, hold, edit, view_attr, margin
):
    recorder = PatchRecorder(page)
    serve_example("energy-overview", edit=edit, hold=hold)
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    recorder.settle()
    messages = recorder.since(0)

    if margin is not None:
        # A dashboard shown once its components ran, in view or edit mode, shows each
        # chart's placeholder, padded for its notes, and then its view in the holder
        # inside it, one tile per message, with the padding for the view's own heading.
        # A grid that arrives with its views already loaded has no swap to check,
        # only the padding it carries.
        padded = [events for events in messages if _changes(events, "body_margin")]
        for events in padded:
            assert _changes(events, view_attr), [e.get("attr") for e in events]
        if padded:
            margins = [e["new"] for events in padded for e in _changes(events, "body_margin")]
        else:
            margins = page.evaluate(_BODY_MARGINS)
        assert margin in margins
    else:
        # One whose load passed its hold deadline puts each view in its loading tile,
        # which has no notes yet, with the view's notes and their padding.
        noted = [
            events
            for events in messages
            if _changes(events, "notes") or _changes(events, "body_margin")
        ]
        assert any(_changes(events, "notes") for events in noted)
        for events in noted:
            assert _changes(events, view_attr), [e.get("attr") for e in events]


_BODY_MARGINS = """() => {
  const margins = []
  for (const view of Object.values(window.Bokeh.index)) {
    for (const model of view.model.document.all_models) {
      if ('body_margin' in model.properties) margins.push(model.body_margin)
    }
  }
  return margins
}"""


def _changes(events, attr):
    return [e for e in events if e.get("attr") == attr]


# The models holding the breadcrumb's state and the trail it shows.
_BREADCRUMB = """() => {
  const found = {}
  for (const view of Object.values(window.Bokeh.index)) {
    for (const model of view.model.document.all_models) {
      if ('current_opens_menu' in model.properties && 'active' in model.properties) {
        found[model.id] = model.active
      }
    }
  }
  return found
}"""


def test_switching_dashboards_never_puts_the_old_trail_back(page, serve_example):
    page.set_viewport_size({"width": 1400, "height": 900})
    recorder = PatchRecorder(page)
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    recorder.settle()
    breadcrumb = page.evaluate(_BREADCRUMB)
    old = {tuple(active) for active in breadcrumb.values() if active}
    assert len(old) == 1, breadcrumb
    mark = recorder.mark()

    page.get_by_role("button", name="Global Overview", exact=True).click()
    page.get_by_role("menuitem", name="Country Profile").click()
    bar = page.locator(".fd-controls-bar")
    expect(bar.get_by_role("combobox", name="Country")).to_be_visible(timeout=LOAD_TIMEOUT)
    recorder.settle()

    # The browser shows the new trail as the menu closes. Until the server rebuilds the
    # trail for the dashboard opened, a trail it sends can only be the old one.
    sent = []
    for events in recorder.since(mark):
        crumbs = [e for e in events if (e.get("model") or {}).get("id") in breadcrumb]
        if any(e.get("attr") == "items" for e in crumbs):
            break
        sent += [
            tuple(e["new"]) for e in crumbs if e.get("attr") in ("active", "path") and e.get("new")
        ]
    assert not old & set(sent), sent


# The boxes of the shown tiles and of the grid they sit in.
_GRID_TILES = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const grid = roots.flatMap((r) => [...r.querySelectorAll(".muuri-grid")])
    .find((g) => g.getBoundingClientRect().width > 0)
  if (!grid) return null
  const box = (el) => {
    const b = el.getBoundingClientRect()
    return {x: b.x, y: b.y, right: b.right, bottom: b.bottom}
  }
  const els = [...grid.querySelectorAll(":scope > .muuri-grid-item")]
    .filter((item) => item.getBoundingClientRect().width > 0)
    .map((item) => item.querySelector(".flowdash-tile"))
  if (els.some((el) => !el)) return null
  const tiles = els.map(box)
  return {grid: box(grid.getRootNode().host), tiles}
}"""


def _gutters(layout):
    """Return the gaps between neighbouring tiles, and between the tiles and the grid's sides."""
    rows: dict[int, list] = {}
    for tile in layout["tiles"]:
        rows.setdefault(round(tile["y"]), []).append(tile)
    between, edges = [], []
    tops = sorted(rows)
    for _, row in sorted(rows.items()):
        row.sort(key=lambda t: t["x"])
        between += [b["x"] - a["right"] for a, b in pairwise(row)]
        edges += [row[0]["x"] - layout["grid"]["x"], layout["grid"]["right"] - row[-1]["right"]]
    between += [
        min(t["y"] for t in rows[b]) - max(t["bottom"] for t in rows[a]) for a, b in pairwise(tops)
    ]
    edges.append(min(t["y"] for t in layout["tiles"]) - layout["grid"]["y"])
    return between, edges


def test_overview_tiles_keep_one_gutter_at_every_width(page, serve_example):
    def one_gutter():
        layout = page.evaluate(_GRID_TILES)
        if not layout or not layout["tiles"]:
            return False
        between, edges = _gutters(layout)
        return bool(between) and all(abs(gap - TILE_GUTTER) <= 1 for gap in between + edges)

    def check_width(width: int):
        wait_until(lambda: past_right_edge(page, ["tabulator"]) == [], page)
        # The grid animates tiles into place after the sidebar settles.
        wait_until(one_gutter, page)
        assert page.evaluate("document.documentElement.scrollWidth") <= width, width

    # Cold-load the narrowest and widest widths; resize across the intermediate widths.
    page.set_viewport_size({"width": 390, "height": 900})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    check_width(390)
    for width in (1024, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        check_width(width)
    page.set_viewport_size({"width": 1920, "height": 900})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    check_width(1920)


# The elements inside a tile, bigger than a chip, that paint a background other than the tile's.
_OPAQUE_IN_TILES = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const tiles = roots.flatMap((r) => [...r.querySelectorAll(".flowdash-tile")])
    .filter((tile) => tile.getBoundingClientRect().width > 0)
  const opaque = []
  for (const tile of tiles) {
    const surface = getComputedStyle(tile).backgroundColor
    const stack = [...tile.children, ...(tile.shadowRoot ? tile.shadowRoot.children : [])]
    while (stack.length) {
      const el = stack.pop()
      const bg = getComputedStyle(el).backgroundColor
      const box = el.getBoundingClientRect()
      if (bg !== "rgba(0, 0, 0, 0)" && bg !== surface && box.width > 60 && box.height > 30) {
        opaque.push(`${el.tagName}.${el.className}`)
      }
      stack.push(...el.children, ...(el.shadowRoot ? el.shadowRoot.children : []))
    }
  }
  return opaque
}"""


def test_overview_views_sit_on_the_tile_surface_in_dark_mode(page, serve_example):
    page.set_viewport_size({"width": 1440, "height": 1600})
    serve_example("energy-overview", dark=True)
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    expect(page.locator(".vega-embed").filter(visible=True).first).to_be_visible(timeout=15000)
    expect(page.locator(".pnx-tabulator").filter(visible=True).first).to_be_visible(timeout=15000)
    # Until the table's own theme stylesheet loads, Tabulator's base one paints it opaque.
    wait_for_stylesheets(page)
    assert page.evaluate(_OPAQUE_IN_TILES) == []


# The KPI tiles: each tile's box and the bottom of the KPI it shows.
_KPI_HEIGHTS = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const inside = (root) => {
    const found = []
    const walk = (node) => {
      for (const el of node.querySelectorAll("*")) {
        found.push(el)
        if (el.shadowRoot) walk(el.shadowRoot)
      }
    }
    walk(root.shadowRoot || root)
    return found
  }
  return roots.flatMap((r) => [...r.querySelectorAll(".flowdash-tile")])
    .filter((tile) => tile.getBoundingClientRect().width > 0)
    .map((tile) => [tile, inside(tile).find((el) => el.classList.contains("fd-kpi"))])
    .filter(([, kpi]) => kpi)
    .map(([tile, kpi]) => {
      const box = tile.getBoundingClientRect()
      return {top: box.top, height: box.height, content: kpi.getBoundingClientRect().bottom - box.top}
    })
}"""


_MEASURE_SLACK = 20


def _settled_kpis(page):
    """Return the four KPI tiles once each holds its rendered KPI and two reads agree."""
    last = []

    def settled():
        kpis = page.evaluate(_KPI_HEIGHTS)
        ready = len(kpis) == 4 and all(k["content"] > 40 for k in kpis)
        ready = ready and all(k["height"] >= k["content"] for k in kpis) and kpis == last
        last[:] = kpis
        return ready

    try:
        wait_until(settled, page)
    except TimeoutError:
        pass
    kpis = page.evaluate(_KPI_HEIGHTS)
    # A tile measured before its KPI rendered must have grown to it.
    collapsed = [k for k in kpis if k["height"] < k["content"]]
    assert not collapsed, f"KPI tiles shorter than their KPI: {collapsed}"
    return kpis


def test_overview_kpis_are_sized_to_their_content_and_line_up(page, serve_example):
    def laid_out(width: int):
        kpis = _settled_kpis(page)
        # The stored 130 px (120 px in the 768 px band) no longer sets their height.
        rows: dict[int, set] = {}
        for kpi in kpis:
            rows.setdefault(round(kpi["top"]), set()).add(round(kpi["height"]))
        assert all(len(heights) == 1 for heights in rows.values()), (width, rows)
        # The tile's padding and frame below the KPI, and the room panel-tiles 0.7.0 adds to a
        # measured height (see the xfail below); it rounds a fractional height up.
        assert all(
            k["height"] <= k["content"] + TILE_GUTTER + 1 + _MEASURE_SLACK + 2 for k in kpis
        ), width
        assert page.evaluate("document.documentElement.scrollWidth") <= width, width

    def check_width(width: int):
        # Each tile is measured and resized through the server after its KPI renders,
        # which a busy runner can take longer for than _settled_kpis waits.
        wait_until(lambda: laid_out(width), page, timeout=LOAD_TIMEOUT)

    # Cold-load the narrowest and widest widths; resize across the intermediate widths.
    page.set_viewport_size({"width": 390, "height": 900})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    check_width(390)
    for width in (1024, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        check_width(width)
    page.set_viewport_size({"width": 1920, "height": 900})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    check_width(1920)


@pytest.mark.xfail(
    strict=True,
    reason="panel-tiles 0.7.0 adds 20 px to every measured content height, whatever the gap",
)
@pytest.mark.parametrize("width", [390, 1440])
def test_overview_kpi_tiles_are_no_taller_than_their_content_and_padding(
    page, serve_example, width
):
    page.set_viewport_size({"width": width, "height": 900})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    kpis = _settled_kpis(page)
    # The tile's padding below the KPI and its 1 px frame.
    assert all(k["height"] <= k["content"] + TILE_GUTTER + 1 + 1 for k in kpis), kpis


# The headline group's frame and the node around it, its cards and the edge labels on the
# canvas, as page boxes (x, y, width, height). Shadow roots are searched too.
_HEADLINE_CANVAS = """() => {
  const all = []
  const walk = (root) => {
    for (const el of root.querySelectorAll("*")) {
      all.push(el)
      if (el.shadowRoot) walk(el.shadowRoot)
    }
  }
  walk(document)
  const box = (el) => {
    const r = el.getBoundingClientRect()
    return [r.x, r.y, r.width, r.height]
  }
  const node = all.find((el) => el.matches?.(".react-flow__node[data-id='group:headline']"))
  if (!node) return null
  const frames = [...node.querySelectorAll(".rf-group")]
  const style = getComputedStyle(node)
  const members = ["totals_now", "totals_prev", "kpi_co2", "kpi_per_capita", "kpi_low_carbon", "kpi_countries"]
  return {
    node: box(node),
    frames: frames.map(box),
    header: frames.length ? box(frames[0].querySelector(".rf-group-header")) : null,
    zoom: new DOMMatrix(getComputedStyle(node.closest(".react-flow__viewport")).transform).a,
    border: style.borderTopStyle,
    outline: style.outlineStyle,
    frameBorder: frames.length ? getComputedStyle(frames[0]).borderTopStyle : null,
    cards: Object.fromEntries(members.map((id) => {
      const card = all.find((el) => el.matches?.(`.react-flow__node[data-id='${id}']`))
      return [id, card ? box(card) : null]
    })),
    labels: all.filter((el) => el.matches?.(".react-flow__edge-textbg")).map(box),
    texts: all.filter((el) => el.matches?.(".react-flow__edge-text")).map((el) => el.textContent),
  }
}"""


def _covering(boxes):
    return [
        (i, j)
        for (i, (ax, ay, aw, ah)), (j, (bx, by, bw, bh)) in itertools.combinations(
            enumerate(boxes), 2
        )
        if ax < bx + bw - 0.5 and bx < ax + aw - 0.5 and ay < by + bh - 0.5 and by < ay + ah - 0.5
    ]


def test_the_headline_group_has_one_frame_and_its_cards_and_labels_stay_apart(page, serve_example):
    page.set_viewport_size({"width": 1600, "height": 1000})
    serve_example("energy-overview", edit=True)
    choose_dataflow(page, timeout=LOAD_TIMEOUT)
    frame = page.locator(".react-flow__node[data-id='group:headline']")
    expect(frame).to_be_visible(timeout=LOAD_TIMEOUT)
    # The KPIs' cards grow once their values arrive, which moves the cards below them.
    expect(page.get_by_text(re.compile(r"Showing Value"))).to_have_count(4, timeout=LOAD_TIMEOUT)

    def settled():
        canvas = page.evaluate(_HEADLINE_CANVAS)
        return canvas is not None and not _covering(list(canvas["cards"].values())) and canvas

    wait_until(lambda: bool(settled()), page, timeout=LOAD_TIMEOUT)
    canvas = settled()
    assert canvas["border"] == "none" and canvas["outline"] == "none"
    assert len(canvas["frames"]) == 1
    (inner,) = canvas["frames"]
    assert all(abs(a - b) <= 1 for a, b in zip(canvas["node"], inner, strict=True))
    # The cards sit _GROUP_PADDING (24 px on the canvas) inside the frame on every side, the
    # top one below its header.
    fx, fy, fw, fh = inner
    cards = canvas["cards"].values()
    _, hy, _, hh = canvas["header"]
    gaps = {
        "left": min(x for x, _, _, _ in cards) - fx,
        "top": min(y for _, y, _, _ in cards) - (hy + hh),
        "right": fx + fw - max(x + w for x, _, w, _ in cards),
        "bottom": fy + fh - max(y + h for _, y, _, h in cards),
    }
    assert all(abs(gap / canvas["zoom"] - 24) <= 1.5 for gap in gaps.values()), gaps
    assert len(canvas["labels"]) >= 2
    assert _covering(canvas["labels"]) == []
    assert any("×" in text for text in canvas["texts"]), canvas["texts"]  # noqa: RUF001

    # Selected, the frame alone shows it: still one outline, around the same box.
    frame.locator(".rf-group-header").click()
    expect(frame).to_have_class(re.compile(r"\bselected\b"))
    selected = page.evaluate(_HEADLINE_CANVAS)
    assert selected["outline"] == "none" and selected["border"] == "none"
    assert selected["frameBorder"] == "solid"
    assert all(
        abs(a - b) <= 1 for a, b in zip(selected["node"], selected["frames"][0], strict=True)
    )
