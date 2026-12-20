"""Read the City Climate dashboard and report in Chromium."""

import sys
from pathlib import Path

import pytest

from panel_flowdash.app import FlowDashApp
from panel_flowdash.command.serve import _load_project_init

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
    assert page.evaluate("focusWork.listeners > 0 && focusWork.timers > 0")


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
