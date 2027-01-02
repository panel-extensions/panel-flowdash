"""Map canvases and controls in dashboard tiles and report blocks."""

import pandas as pd
import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import DeckGL, FlowDash, register

from .util import DASHBOARD_LOAD_TIMEOUT, center, serve_component, stable_box, stable_boxes

expect = pytest.importorskip("playwright.sync_api").expect
hv = pytest.importorskip("holoviews")
hv.extension("bokeh")

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

POINTS = pd.DataFrame({"lon": [-122.42, -122.27, -122.08], "lat": [37.78, 37.8, 37.39]})


@register(page=False, component=True, title="Stations")
def stations(config):
    return DeckGL(
        data=POINTS,
        spec={
            "layers": [
                {
                    "@@type": "ScatterplotLayer",
                    "getPosition": "@@=[lon, lat]",
                    "getRadius": 1600,
                    "radiusMinPixels": 6,
                }
            ]
        },
    ).__panel__()


@register(page=False, component=True, title="Locations")
def locations(config):
    x, y = hv.Tiles.lon_lat_to_easting_northing(POINTS.lon, POINTS.lat)
    tiles = hv.element.tiles.EsriImagery()
    overlay = tiles * hv.Points((x, y)).opts(size=12)
    return pn.pane.HoloViews(overlay)


@register(page=False, component=True, title="Curve")
def curve(config):
    return pn.pane.HoloViews(hv.Curve([1, 2, 3]).opts(responsive=True))


DOC = """\
flowdash: 1
title: Bay Area
settings: {tile_titles: %(titled)s}
nodes:
  stations: {component: T/Stations, position: [0, 0]}
  locations: {component: T/Locations, position: [0, 150]}
layout:
  tiles:
  - {node: stations, width: 50, height: 330, framed: true}
  - {node: locations, width: 50, height: 330, framed: true}
report:
  title: Bay Area
  blocks:
  - {node: stations, height: 330}
  - {node: locations, height: 330, caption: "%(caption)s"}
"""


def _serve(page, surface, dark=False, *, titled=False, chart=locations):
    editor = FlowDash(
        {"T/Stations": stations, "T/Locations": chart},
        notifications=False,
        editable=surface == "layout",
    )
    caption = "Station locations" if titled else ""
    editor.import_dashboard(DOC % {"titled": titled, "caption": caption})
    if surface == "report":
        editor.surface = "report"
    serve_component(page, pn.ui.Page(main=[editor], dark_theme=dark))
    if surface == "layout":
        page.get_by_role("button", name="Layout", exact=True).click()
    return page.locator(".fd-report-node" if surface == "report" else ".flowdash-tile")


def _fills(frame, content, border=1):
    box = frame.bounding_box()
    return content.bounding_box() == pytest.approx(
        {
            "x": box["x"] + border,
            "y": box["y"] + border,
            "width": box["width"] - 2 * border,
            "height": box["height"] - 2 * border,
        },
        abs=1,
    )


def _check_map(page, card, selector, controls, dashboard):
    canvas = card.locator(selector).first
    expect(canvas).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    stable_box(card, page)
    wait_until(lambda: _fills(card, canvas), page)
    if dashboard:
        card.hover()
        actions = card.locator(".flowdash-tile-header").bounding_box()
    rect = card.bounding_box()
    for control in controls:
        locator = card.locator(control).first
        expect(locator).to_be_visible()
        box = locator.bounding_box()
        assert rect["x"] <= box["x"] <= rect["x"] + rect["width"] - box["width"]
        assert rect["y"] <= box["y"] <= rect["y"] + rect["height"] - box["height"]
        if dashboard:
            assert (
                box["x"] + box["width"] <= actions["x"]
                or box["y"] >= actions["y"] + actions["height"]
            )


@pytest.mark.parametrize("surface", ["dashboard", "report"])
def test_maps_fill_the_card(page, surface):
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    cards = _serve(page, surface, dark=surface == "report")
    dashboard = surface == "dashboard"
    deck = cards.filter(has=page.locator(".deckgl"))
    tiles = cards.filter(has=page.locator(".bk-Canvas"))
    for width in (1152, 390):
        page.set_viewport_size({"width": width, "height": 900})
        _check_map(page, deck, ".deckgl > canvas", [".maplibregl-ctrl-attrib"], dashboard)
        wait_until(lambda: _fills(deck, deck.locator(".maplibregl-canvas")), page)
        _check_map(
            page,
            tiles,
            ".bk-Canvas canvas",
            [".bk-Toolbar", ".bk-tool-icon-pan", ".bk-Panel a"],
            dashboard,
        )
        assert _fills(tiles, tiles.locator(".bk-CartesianFrame"))
        credit = tiles.locator(".bk-Panel").filter(has=page.locator("a"))
        expect(credit).to_have_css("translate", "-6px -4px")
    for sheet in ("dashboard", "map-attribution", "map-toolbar"):
        assert any(f"/panel-flowdash/css/{sheet}.css?v=" in url for url in requests), sheet


@pytest.mark.parametrize("surface", ["dashboard", "report"])
def test_map_meets_card_edges_beside_title_or_caption(page, surface):
    cards = _serve(page, surface, titled=True)
    card = cards.filter(has=page.locator(".bk-Canvas"))
    canvas = card.locator(".bk-Canvas canvas").first
    expect(canvas).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    frame, box = stable_boxes([card, canvas], page)
    assert box["x"] == pytest.approx(frame["x"] + 1, abs=1)
    assert box["width"] == pytest.approx(frame["width"] - 2, abs=1)
    bottom = box["y"] + box["height"]
    if surface == "dashboard":
        expect(card.locator(".flowdash-tile-titles")).to_have_text("Locations")
        header = card.locator(".flowdash-tile-header").bounding_box()
        assert box["y"] >= header["y"] + header["height"]
        assert bottom == pytest.approx(frame["y"] + frame["height"] - 1, abs=1)
    else:
        caption = card.get_by_text("Station locations", exact=True).bounding_box()
        assert box["y"] == pytest.approx(frame["y"] + 1, abs=1)
        assert caption["y"] >= bottom + 8
        assert caption["x"] == pytest.approx(frame["x"] + 9, abs=1)
        row = card.locator(".child-wrapper > *").filter(has_text="Station locations").last
        expect(row).to_have_css("padding-bottom", "8px")
        expect(row).to_have_css("padding-right", "8px")


def test_split_maps_keep_their_desktop_resolution(page):
    page.set_viewport_size({"width": 1460, "height": 860})
    cards = _serve(page, "layout")
    page.get_by_role("button", name="Show the dataflow beside").click()
    expect(page.locator(".gutter")).to_be_visible()
    for selector in (".deckgl > canvas", ".maplibregl-canvas", ".bk-Canvas canvas"):
        card = cards.filter(has=page.locator(selector))
        canvas = card.locator(selector).first
        expect(canvas).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        wait_until(lambda card=card, canvas=canvas: _fills(card, canvas, border=0), page)
        assert canvas.evaluate("el => el.clientWidth") > 550
        assert canvas.bounding_box()["width"] < 300


def test_responsive_curve_has_height_after_opening_layout(page):
    page.set_viewport_size({"width": 1500, "height": 1000})
    cards = _serve(page, "layout", chart=curve)
    canvas = cards.locator(".bk-Canvas canvas").first
    expect(canvas).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    wait_until(lambda: canvas.bounding_box()["height"] > 200, page)


def _drag_taller(page, selector):
    item = page.locator(".muuri-grid-item").filter(has=page.locator(selector))
    card = item.locator(".flowdash-tile")
    canvas = item.locator(selector).first
    expect(canvas).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    x, y = center(stable_box(item.locator(".muuri-handle.resize"), page))
    before = card.bounding_box()["height"]
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 100, steps=10)
    page.mouse.up()
    wait_until(lambda: card.bounding_box()["height"] > before + 50, page)
    wait_until(lambda: _fills(card, canvas), page)


def test_map_canvas_follows_drag_resize_after_opening_layout(page):
    """The figure can have a height while its canvas is still zero pixels tall."""
    page.set_viewport_size({"width": 1500, "height": 1000})
    _serve(page, "layout")
    _drag_taller(page, ".bk-Canvas canvas")
    _drag_taller(page, ".deckgl > canvas")


@pytest.mark.parametrize(
    ("title", "selector"), [("Locations", ".bk-Canvas canvas"), ("Stations", ".deckgl > canvas")]
)
def test_expanded_map_fills_dialog_and_returns_to_tile(page, title, selector):
    cards = _serve(page, "dashboard")
    card = cards.filter(has=page.locator(selector))
    expect(card).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    card.hover()
    card.get_by_role("button", name=f"Expand {title}").click()
    content = page.get_by_role("dialog").locator(".MuiDialogContent-root")
    canvas = content.locator(selector).first
    expect(canvas).to_be_visible()
    wait_until(lambda: _fills(content, canvas, border=0), page)
    page.keyboard.press("Escape")
    expect(card.locator(selector).first).to_be_visible()
    wait_until(lambda: _fills(card, card.locator(selector).first), page)


def test_maps_keep_their_canvas_and_size_across_dataflow_and_layout(page):
    """Maps stay mounted while Dataflow is shown, so they keep their camera and WebGL context."""
    page.set_viewport_size({"width": 1460, "height": 860})
    cards = _serve(page, "layout")
    selectors = (".deckgl > canvas", ".maplibregl-canvas", ".bk-Canvas canvas")
    canvases = []
    for selector in selectors:
        card = cards.filter(has=page.locator(selector))
        canvas = card.locator(selector).first
        expect(canvas).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        wait_until(lambda card=card, canvas=canvas: _fills(card, canvas), page)
        canvas.evaluate("el => { el.__fdTag = true }")
        canvases.append((card, canvas))

    for tab in ("Dataflow", "Layout", "Dataflow", "Layout"):
        page.get_by_role("button", name=tab, exact=True).click()
        if tab == "Dataflow":
            expect(page.locator(".react-flow__pane").first).to_be_visible()
    for card, canvas in canvases:
        expect(canvas).to_be_visible()
        wait_until(lambda card=card, canvas=canvas: _fills(card, canvas), page)
        assert canvas.evaluate("el => el.__fdTag === true")
