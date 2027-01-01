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


def _chart(page, title):
    return page.locator(".vega-embed").filter(has=page.get_by_text(title, exact=True)).first


def _boxes(chart, selector):
    return chart.locator(selector).evaluate_all(
        "els => els.map(e => e.getBoundingClientRect()).filter(r => r.width && r.height)"
        ".map(r => ({x: r.x, y: r.y, width: r.width, height: r.height}))"
    )


def _overlap(a, b, gap=0):
    """Whether boxes *a* and *b* overlap or come closer than *gap* pixels across."""
    return (
        a["x"] < b["x"] + b["width"] + gap
        and b["x"] < a["x"] + a["width"] + gap
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


def test_positions_per_day_draws_a_bar_and_a_label_per_day(page, project):
    serve(page, project, "us-waters", 1440, False)
    days = _chart(page, "Positions per day")
    expect(days.locator("svg.marks")).to_be_visible(timeout=60000)
    bars = _boxes(days, ".mark-rect.role-mark path")
    assert len({round(b["x"]) for b in bars}) == 3
    assert min(b["width"] for b in bars) > 10
    labels = days.locator(".role-axis-label text").evaluate_all(
        "els => els.map(e => e.textContent).filter(t => / Mar$/.test(t))"
    )
    assert labels == ["25 Mar", "26 Mar", "27 Mar"]


@pytest.mark.parametrize("width", [1440, 390])
def test_the_baltimore_legend_labels_do_not_overlap(page, project, width):
    serve(page, project, "baltimore", width, False)
    calls = _chart(page, "Cargo ships and tankers a day")
    expect(calls.locator("svg.marks")).to_be_visible(timeout=60000)
    labels = _boxes(calls, ".role-legend-label text")
    symbols = _boxes(calls, ".role-legend-symbol path")
    assert len(labels) == len(symbols) == 4
    assert not any(_overlap(a, b) for i, a in enumerate(labels) for b in labels[i + 1 :])
    assert not any(_overlap(label, symbol, gap=4) for label in labels for symbol in symbols)


def test_the_port_legend_shows_whole_names(page, project):
    serve(page, project, "ports", 1440, False)
    daily = _chart(page, "Vessels a day")
    expect(daily.locator("svg.marks")).to_be_visible(timeout=60000)
    label = daily.locator(".role-legend-label text", has_text="Los Angeles and Long Beach")
    expect(label).to_have_count(1)
    svg = daily.locator("svg.marks").bounding_box()
    box = label.bounding_box()
    assert box["x"] + box["width"] <= svg["x"] + svg["width"]


def test_baltimore_dashboard_and_report(page, project):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    serve(page, project, "baltimore", 1440, False)
    expect(page.locator("canvas[data-selection-tool]").first).to_be_visible(timeout=60000)
    expect(page.get_by_text("Before", exact=True).first).to_be_visible()
    expect(page.locator(".vega-embed svg.marks")).to_have_count(3, timeout=30000)
    expect(page.locator(".fd-kpi-value").filter(has_text="%")).to_have_text("-39%")
    page.get_by_role("button", name="More actions").first.click()
    page.get_by_role("menuitem", name="Report", exact=True).click()
    report = page.locator(".flowdash-report")
    expect(report.get_by_text("AIS positions", exact=False).first).to_be_visible(timeout=30000)
    expect(report.get_by_text("{{")).to_have_count(0)
    expect(report.get_by_text("a change of -39%.", exact=False)).to_be_visible()
    # The first open reads the report rather than editing it.
    assert "edit=true" not in page.url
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
