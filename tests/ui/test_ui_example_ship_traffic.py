"""Brush the Ship Traffic map in Chromium and read the Baltimore report."""

import os
import sys
from pathlib import Path

import pytest

from panel_flowdash.app import FlowDashApp
from panel_flowdash.command.serve import _load_project_init

from .util import serve_component

expect = pytest.importorskip("playwright.sync_api").expect
pytest.importorskip("datashader_rs")
pytestmark = [
    pytest.mark.ui,
    pytest.mark.skipif(
        not os.environ.get("FLOWDASH_DATASHADER_BUNDLE"),
        reason="requires the datashader-js deck.gl build",
    ),
]
EXAMPLE = Path(__file__).parents[2] / "examples" / "ship_traffic"


@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setenv("SHIP_TRAFFIC_DB", str(tmp_path / "assets.db"))
    monkeypatch.setenv("SHIP_TRAFFIC_DATA", str(tmp_path / "full"))
    monkeypatch.syspath_prepend(str(EXAMPLE))
    project = _load_project_init(EXAMPLE, None)
    yield project
    project.store.close()
    sys.modules.pop("Sources.ais", None)
    sys.modules.pop("Sources", None)


def serve(page, project, dashboard, width, dark):
    page.set_viewport_size({"width": width, "height": 1000})
    routes = FlowDashApp.build_routes(
        EXAMPLE,
        project=EXAMPLE / "flowdash.yaml",
        store=project.store,
        home_dashboard=dashboard,
        page_options={"dark_theme": dark},
        admin_link=False,
        notifications=False,
    )
    serve_component(page, routes)


@pytest.mark.parametrize("width,dark", [(1440, False), (390, True)])
def test_box_on_the_map_filters_the_kpis(page, project, width, dark):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    serve(page, project, "us-waters", width, dark)
    canvas = page.locator("canvas[data-selection-tool]").first
    expect(canvas).to_be_visible(timeout=60000)
    # The committed sample: one position per vessel an hour over three days.
    total = page.get_by_text("884,812", exact=True)
    expect(total).to_be_visible(timeout=30000)
    expect(page.locator(".vega-embed svg.marks")).to_have_count(3, timeout=30000)
    page.get_by_text("Box", exact=True).first.click()
    expect(canvas).to_have_attribute("data-selection-tool", "box")
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    x, y = box["x"] + box["width"] * 0.6, box["y"] + box["height"] * 0.3
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + box["width"] * 0.25, y + box["height"] * 0.4, steps=8)
    page.mouse.up()
    expect(total).to_have_count(0, timeout=30000)
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert not errors


def test_baltimore_dashboard_and_report(page, project):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    serve(page, project, "baltimore", 1440, False)
    expect(page.locator("canvas[data-selection-tool]").first).to_be_visible(timeout=60000)
    expect(page.get_by_text("Before", exact=True).first).to_be_visible()
    expect(page.locator(".vega-embed svg.marks")).to_have_count(3, timeout=30000)
    page.get_by_role("button", name="More actions").first.click()
    page.get_by_role("menuitem", name="Report", exact=True).click()
    report = page.locator(".flowdash-report")
    expect(report.get_by_text("AIS positions", exact=False).first).to_be_visible(timeout=30000)
    expect(report.get_by_text("{{")).to_have_count(0)
    assert not errors


def test_the_basemap_follows_the_tile(page, project):
    serve(page, project, "us-waters", 1440, False)
    basemap = page.locator(".maplibregl-map").first
    expect(basemap.locator("canvas.maplibregl-canvas")).to_be_visible(timeout=60000)
    # A sidebar or drawer resizes the tile without a window resize event.
    basemap.evaluate("el => { el.style.width = '320px' }")
    expect(basemap.locator("canvas.maplibregl-canvas")).to_have_js_property(
        "clientWidth", 320, timeout=10000
    )
