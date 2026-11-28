"""UI tests for the energy transition example: the overview opens, follows its controls and reads as a report."""

import importlib.util
import sys
from pathlib import Path

import pytest

from panel_flowdash import MemoryDashboardStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.registry import build_registry

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

EXAMPLE = Path(__file__).parents[2] / "examples" / "energy_transition"
SECTIONS = {"_energy", "Sources", "Controls", "Transforms", "Views", "Explore"}
LOAD_TIMEOUT = 45000

pytestmark = [
    pytest.mark.ui,
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "countries.csv.gz").exists(), reason="Example data not available."
    ),
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
    pytest.mark.filterwarnings("ignore:reference already known"),
]


@pytest.fixture
def serve_example(page, tmp_path, monkeypatch):
    monkeypatch.setenv("ENERGY_DB", str(tmp_path / "dashboards.db"))
    monkeypatch.setattr(sys, "path", [str(EXAMPLE), *sys.path])
    spec = importlib.util.spec_from_file_location(
        "energy_transition_init", EXAMPLE / "__init__.py"
    )
    project = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(project)
    project.store.close()
    store = MemoryDashboardStore()
    project.seed_dashboards(store, resolve_identity().user)
    registry = build_registry(EXAMPLE)

    def serve(dashboard_id):
        def app():
            return FlowDashApp(
                registry=registry,
                store=store,
                home_dashboard=dashboard_id,
                notifications=False,
                editor_options=project.editor_options,
                page_options=project.page_options,
            )

        serve_component(page, app)

    yield serve
    for name in list(sys.modules):
        if name.split(".")[0] in SECTIONS:
            del sys.modules[name]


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

    page.get_by_role("button", name="Report").first.click()

    expect(page.get_by_text("The state of the energy transition").first).to_be_visible(
        timeout=15000
    )
    expect(
        page.get_by_text("United States", exact=True).filter(visible=True).first
    ).to_be_visible()
    expect(page.get_by_text("{{", exact=False).filter(visible=True)).to_have_count(0)
