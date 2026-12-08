"""The energy transition example: modules import, dashboards load and run, the template fills."""

import importlib.util
import sys
from pathlib import Path

import panel as pn
import pytest

from panel_flowdash import FlowDash, MemoryAssetStore, Predicate, Selection
from panel_flowdash.agent import dashboard_from_yaml
from panel_flowdash.export import export_report
from panel_flowdash.registry import build_registry
from panel_flowdash.templates import DataBinding, fill_template, find_templates

EXAMPLE = Path(__file__).parents[1] / "examples" / "energy_transition"
SEEDS = sorted(p.stem for p in (EXAMPLE / "_dashboards").glob("*.yaml"))
SECTIONS = {"_energy", "Sources", "Controls", "Transforms", "Views", "Explore"}

pytestmark = [
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "countries.csv.gz").exists(), reason="Example data not available."
    ),
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
]


@pytest.fixture
def project(tmp_path, monkeypatch):
    """The example's ``__init__.py``, executed with its dashboards stored under *tmp_path*."""
    monkeypatch.setenv("ENERGY_DB", str(tmp_path / "dashboards.db"))
    monkeypatch.setattr(sys, "path", [str(EXAMPLE), *sys.path])
    spec = importlib.util.spec_from_file_location(
        "energy_transition_init", EXAMPLE / "__init__.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    module.store.close()
    for name in list(sys.modules):
        if name.split(".")[0] in SECTIONS:
            del sys.modules[name]


@pytest.fixture
def editor(project):
    store = MemoryAssetStore()
    project.seed_dashboards(store, "demo")
    editor = FlowDash(str(EXAMPLE), store=store, **project.editor_options)
    yield editor
    editor.dispose()


def state(editor, node):
    return editor.graph.get_state(node)


def test_every_module_imports(project):
    registry = build_registry(EXAMPLE)
    components = [e for e in registry.values() if e.metadata.component]
    assert len(components) == 13
    assert [e.app_id for e in registry.values() if e.metadata.page] == ["Explore/about"]
    for entry in registry.values():
        assert entry.load() is not None, entry.app_id
        assert entry.metadata.description, entry.app_id
        assert entry.metadata.icon, entry.app_id
    roles = {
        e.app_id: set(e.metadata.tags) & {"source", "transform", "view", "widget"}
        for e in components
    }
    assert all(len(r) == 1 for r in roles.values()), roles


def test_about_page_renders(project):
    assert isinstance(build_registry(EXAMPLE)["Explore/about"].load()(), pn.viewable.Viewable)


def test_seeding_is_idempotent(project):
    assert sorted(project.seed_dashboards(MemoryAssetStore(), "demo")) == SEEDS
    assert project.seed_dashboards(project.store, "demo") == []


@pytest.mark.parametrize("asset_id", SEEDS)
def test_seeded_dashboard_loads_and_computes(editor, asset_id):
    doc = dashboard_from_yaml((EXAMPLE / "_dashboards" / f"{asset_id}.yaml").read_text())
    editor.load(asset_id)

    assert editor._placeholders() == {}
    assert editor._unresolved_edges == []
    assert len(editor.graph.edges) == len(doc["edges"])
    for node in editor.graph.node_ids:
        assert not editor.graph.get_failures(node).failed, node


def test_overview_kpis_follow_the_year(editor):
    editor.load("energy-overview")
    co2 = state(editor, "kpi_co2")
    assert co2.value == pytest.approx(37048, rel=0.01)
    assert co2.reference == pytest.approx(36460, rel=0.01)
    assert state(editor, "kpi_countries").value == 220

    state(editor, "year").year = 2010
    assert state(editor, "kpi_co2").value == pytest.approx(32244, rel=0.01)
    assert state(editor, "changes").changes.empty
    assert state(editor, "snap").snapshot["year"].eq(2010).all()


def test_map_selection_narrows_the_trend(editor):
    editor.load("energy-overview")
    state(editor, "map").selection = Selection(
        (Predicate("iso_code", "in", ("USA", "CHN")),), source="map"
    )
    assert set(state(editor, "map_pick").filtered["iso_code"]) == {"USA", "CHN"}
    assert set(state(editor, "trend").countries["country"]) == {"United States", "China"}


def test_change_ranks_the_largest_cuts_first(editor):
    editor.load("energy-overview")
    changes = state(editor, "changes").changes
    assert changes["change"].is_monotonic_increasing
    assert changes["before"].min() >= 20
    assert changes["country"].iat[0] == "United States"


def test_report_fills_its_placeholders_and_draws_its_charts(editor):
    pytest.importorskip("vl_convert")
    editor.load("energy-overview")
    text = export_report(editor, "md").data.decode()

    assert "**37,048 Mt of CO₂**" in text
    assert "- **United States** (North America): 5,664 Mt to 4,924 Mt, -13%" in text
    assert "could not be drawn" not in text
    assert "{{" not in text


def test_project_template_fills_a_working_country_profile(project):
    (template,) = [t for t in find_templates(EXAMPLE) if t.origin == "project"]
    doc = fill_template(
        template,
        {"data": DataBinding("Sources/owid", port="countries"), "measure": "co2_per_capita"},
    )
    store = MemoryAssetStore()
    from panel_flowdash import AssetModel
    from panel_flowdash.templates import to_dashboard_dict

    model = AssetModel.from_dict(
        {**to_dashboard_dict(doc), "asset_id": "profile", "user_id": "demo"}
    )
    store.save_asset(model)
    editor = FlowDash(str(EXAMPLE), store=store)
    try:
        editor.load("profile")
        assert editor._placeholders() == {}
        assert state(editor, "rows").rows["iso_code"].eq("DEU").all()
        assert state(editor, "trend").metric == "co2_per_capita"
        assert state(editor, "kpi_measure").value == pytest.approx(6.79, abs=0.01)
    finally:
        editor.dispose()


def test_source_reports_its_provenance(project):
    source = build_registry(EXAMPLE)["Sources/owid"].load()()
    provenance = source.__flowdash_provenance__()
    assert provenance.label == "Our World in Data"
    assert "CC BY 4.0" in provenance.detail


def test_point_selection_survives_new_data(project):
    from _energy import vega

    pane = vega(
        {
            "data": {"values": [{"a": 1}]},
            "params": [{"name": "pick", "select": {"type": "point", "fields": ["a"]}}],
            "mark": "bar",
        }
    )
    pane.selection.pick = [{"a": 1}]
    pane.object = {**pane.object, "data": {"values": [{"a": 2}]}}
    assert pane.selection.pick == []


def test_overview_kpis_follow_their_content_and_the_layout_saves_as_stored(editor):
    editor.load("energy-overview")
    editor.mode = "dashboard"
    stored = editor.to_model()
    grid = editor._tile_grid
    kpis = {"kpi_co2", "kpi_per_capita", "kpi_low_carbon", "kpi_countries"}

    for layout in (grid.layout, *grid.responsive_layouts.values()):
        heights = dict(zip(editor._grid_ids, (e.get("height") for e in layout), strict=False))
        assert {k for k, h in heights.items() if h is None and k in kpis} == kpis
        assert heights["map"] is not None and heights["trend"] is not None
    # Saved as the file stores it: the KPIs keep their heights in the base layout and the band.
    doc = dashboard_from_yaml((EXAMPLE / "_dashboards" / "energy-overview.yaml").read_text())

    def heights(layout):
        return {e["instance_id"]: e.get("height") for e in layout}

    assert heights(stored.tile_layout) == heights(doc["tile_layout"])
    assert {band: heights(layout) for band, layout in stored.responsive_layouts.items()} == {
        band: heights(layout) for band, layout in doc["responsive_layouts"].items()
    }
