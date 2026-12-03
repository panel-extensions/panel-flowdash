"""UI tests for the energy transition example: the overview opens, follows its controls and reads as a report."""

import importlib.util
import sys
from pathlib import Path

import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.registry import build_registry

from .util import past_right_edge, serve_component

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
    store = MemoryAssetStore()
    project.seed_dashboards(store, resolve_identity().user)
    registry = build_registry(EXAMPLE)

    def serve(asset_id):
        def app():
            return FlowDashApp(
                registry=registry,
                store=store,
                home_dashboard=asset_id,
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


@pytest.mark.parametrize("width", [390, 768])
def test_overview_kpis_fit_a_phone_and_a_tablet(page, serve_example, width):
    page.set_viewport_size({"width": width, "height": 844})
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)
    tiles = page.locator(".flowdash-tile").filter(visible=True)
    # Two KPIs to a row in the narrow band, each inside the window with the grid's gutter.
    wait_until(lambda: past_right_edge(page, ["tabulator"]) == [], page)
    boxes = [tiles.nth(i).bounding_box() for i in range(4)]
    assert boxes[0]["y"] == boxes[1]["y"] and boxes[1]["x"] > boxes[0]["x"]
    for box in boxes:
        assert box["x"] + box["width"] <= width - 8
    assert [k["text"] for k in page.evaluate(_KPI_TILES) if k["clipped"]] == []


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
    # The KPIs and the country picker each show where their numbers come from.
    wait_until(lambda: page.evaluate(_NOTE_OVERLAPS)["chips"] >= 4, page)
    assert page.evaluate(_NOTE_OVERLAPS)["overlaps"] == []


def test_controls_follow_the_dashboard_switcher(page, serve_example):
    page.set_viewport_size({"width": 1400, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    serve_example("energy-overview")
    expect(shown(page, "37,048 Mt")).to_be_visible(timeout=LOAD_TIMEOUT)

    # Each swap empties the sidebar and fills it again with the editor on the page.
    controls = {"Country Profile": "Country", "Global Overview": "Metric"}
    current = "Global Overview"
    for target in ["Country Profile", "Global Overview"] * 2:
        page.get_by_role("button", name=current, exact=True).click()
        page.get_by_role("menuitem", name=target).click()
        # Each swap loads a whole dashboard, as long as the first load can take.
        expect(page.get_by_role("button", name=target, exact=True)).to_be_visible(
            timeout=LOAD_TIMEOUT
        )
        panel = page.locator(".fd-controls-panel")
        expect(panel.get_by_role("combobox", name=controls[target])).to_be_visible(
            timeout=LOAD_TIMEOUT
        )
        current = target
    assert errors == []
