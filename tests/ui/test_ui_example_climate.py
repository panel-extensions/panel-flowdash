"""Read the City Climate dashboard and report in Chromium."""

import sys
from pathlib import Path

import pytest

from panel_flowdash import FlowDash
from panel_flowdash.app import FlowDashApp
from panel_flowdash.command.serve import _load_project_init
from panel_flowdash.ui.states import VIEW_LOADING_CLASS

from .util import serve_component

expect = pytest.importorskip("playwright.sync_api").expect
pytestmark = pytest.mark.ui
EXAMPLE = Path(__file__).parents[2] / "examples" / "climate"


@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIMATE_DB", str(tmp_path / "assets.db"))
    monkeypatch.syspath_prepend(str(EXAMPLE))
    project = _load_project_init(EXAMPLE, None)
    yield project
    project.store.close()
    sys.modules.pop("Sources.climate", None)
    sys.modules.pop("Sources", None)


def _serve_climate(page, project, dark=False):
    routes = FlowDashApp.build_routes(
        EXAMPLE,
        project=EXAMPLE / "flowdash.yaml",
        store=project.store,
        home_dashboard="city-climate",
        page_options={"dark_theme": dark},
        admin_link=False,
        notifications=False,
    )
    serve_component(page, routes)
    expect(page.get_by_text("+0.60 °C", exact=True).first).to_be_visible(timeout=30000)


def test_climate_dialog_focus_starts_only_on_open(page, project):
    """Closed dialogs must not poll for fields or listen for input in view mode."""
    page.add_init_script("""
        window.focusWork = {listeners: 0, timers: 0}
        const listen = window.addEventListener
        window.addEventListener = function(type, callback, options) {
            if (['keydown', 'pointerdown'].includes(type) && options?.capture &&
                new Error().stack.includes('Shell.bundle.js')) focusWork.listeners++
            return listen.apply(this, arguments)
        }
        const schedule = window.setTimeout
        window.setTimeout = function(callback, delay) {
            if (delay === 50 && new Error().stack.includes('Shell.bundle.js')) focusWork.timers++
            return schedule.apply(this, arguments)
        }
    """)
    _serve_climate(page, project)
    assert page.evaluate("focusWork") == {"listeners": 0, "timers": 0}

    page.get_by_role("button", name="More actions").first.click()
    page.get_by_role("menuitem", name="Settings").click()
    expect(page.get_by_role("dialog").get_by_label("Name", exact=True)).to_be_focused()
    page.wait_for_function("focusWork.listeners >= 2")


@pytest.mark.parametrize("width,dark", [(1440, False), (390, True)])
def test_city_climate_dashboard_and_report(page, project, width, dark):
    page.set_viewport_size({"width": width, "height": 1050})
    _serve_climate(page, project, dark)
    charts = page.locator(".vega-embed svg.marks")
    expect(charts).to_have_count(3, timeout=30000)
    for chart in charts.all():
        expect(chart).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    expect(page.locator(".bk-panel-models-deckgl-DeckGLPlot canvas").first).to_be_visible(
        timeout=20000
    )

    page.get_by_role("combobox", name="City").click()
    page.get_by_role("listbox").get_by_text("Berlin", exact=True).click()
    page.keyboard.press("Escape")
    expect(page.get_by_text("+0.63 °C", exact=True).first).to_be_visible(timeout=15000)

    page.get_by_role("button", name="More actions").first.click()
    page.get_by_role("menuitem", name="Report", exact=True).click()
    report = page.locator(".flowdash-report")
    expect(report.get_by_text("1.63 °C warmer")).to_be_visible(timeout=20000)
    expect(report.get_by_text("14.6 more warm nights")).to_be_visible(timeout=20000)
    expect(report.get_by_text("{{")).to_have_count(0)


def test_a_city_filter_updates_the_map_and_charts_in_place(page, project):
    """The map keeps its basemap and the charts their views; only their rows change."""
    page.add_init_script("""
        window.mapsCreated = 0
        const wrap = setInterval(() => {
            const lib = window.maplibregl
            if (!lib) return
            clearInterval(wrap)
            const Map = lib.Map
            lib.Map = function(...args) { window.mapsCreated++; return new Map(...args) }
            lib.Map.prototype = Map.prototype
        }, 1)
    """)
    _serve_climate(page, project)
    expect(page.locator(".vega-embed svg.marks")).to_have_count(3, timeout=30000)
    expect(page.locator(".bk-panel-models-deckgl-DeckGLPlot canvas").first).to_be_visible(
        timeout=20000
    )
    page.wait_for_function("window.mapsCreated > 0", timeout=20000)
    # Every placeholder has made way for its view, so the page is done loading.
    expect(page.locator(f".{VIEW_LOADING_CLASS}")).to_have_count(0, timeout=20000)
    page.wait_for_function("Bokeh.documents[0].is_idle", timeout=20000)
    views = """() => [...Bokeh.documents[0]._all_models.values()]
        .filter(m => /(DeckGLPlot|VegaPlot)$/.test(m.type)).map(m => m.id).sort()"""
    rows = """() => [...Bokeh.documents[0]._all_models.values()]
        .find(m => /DeckGLPlot$/.test(m.type)).data_sources[0].get_length()"""
    before, all_rows = page.evaluate(views), page.evaluate(rows)
    assert len(before) == 4
    # Keep the Vega views on screen to tell a re-embed apart from the same model.
    page.evaluate("""() => {
        window.mapsBefore = window.mapsCreated
        window.vegaViews = [...Bokeh.documents[0]._all_models.values()]
            .filter(m => /VegaPlot$/.test(m.type))
            .map(m => Bokeh.index.find_one_by_id(m.id).vega_view)
    }""")
    assert page.evaluate("window.vegaViews.filter(Boolean).length") == 3
    # The charts render inside shadow roots, which document.querySelectorAll cannot see.
    marks = page.locator(".vega-embed svg.marks")
    assert (
        marks.evaluate_all("""svgs => {
        window.marksSvgs = svgs
        window.marksBefore = svgs.map(svg => svg.innerHTML)
        return svgs.length
    }""")
        == 3
    )

    page.get_by_role("combobox", name="City").click()
    page.get_by_role("listbox").get_by_text("Berlin", exact=True).click()
    page.keyboard.press("Escape")
    expect(page.get_by_text("+0.63 °C", exact=True).first).to_be_visible(timeout=15000)
    page.wait_for_function(f"({rows})() < {all_rows}", timeout=15000)
    page.wait_for_function(
        """() => window.marksSvgs.every(
            (svg, i) => svg.isConnected && svg.innerHTML !== window.marksBefore[i])""",
        timeout=15000,
    )

    assert page.evaluate(views) == before
    assert page.evaluate("""() => window.vegaViews.every((view, i) => view === [
        ...Bokeh.documents[0]._all_models.values()].filter(m => /VegaPlot$/.test(m.type))
        .map(m => Bokeh.index.find_one_by_id(m.id).vega_view)[i])""")
    assert page.evaluate("window.mapsCreated - window.mapsBefore") == 0


def test_the_month_heatmap_draws_the_mean_of_every_row(page, project):
    """The source averages the rows, and Vega draws one cell per year and month from them."""
    editor = FlowDash(str(EXAMPLE), store=project.store, notifications=False)
    editor.load("city-climate")
    monthly = editor.graph.get_state("climate").monthly
    editor.dispose()
    means = monthly.groupby(["year", "month"]).anomaly.mean()

    _serve_climate(page, project)
    # The bars of the annual chart are rect marks too.
    cells = page.locator('.vega-embed svg.marks g.mark-rect path[aria-label*="Month: "]')
    expect(cells).to_have_count(len(means), timeout=30000)
    labels = cells.evaluate_all("paths => paths.map(p => p.getAttribute('aria-label'))")
    drawn = {}
    for label in labels:
        fields = dict(part.split(": ", 1) for part in label.split("; "))
        drawn[int(fields["Year"]), int(fields["Month"])] = float(
            fields["Change (°C)"].replace("\u2212", "-")
        )
    assert drawn.keys() == set(means.index)
    for key, mean in means.items():
        assert drawn[key] == pytest.approx(mean, abs=0.005)
