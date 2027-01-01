"""The wind energy example: every module imports and every seeded dashboard loads and runs."""

import importlib
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import panel as pn
import param
import pytest

from panel_flowdash import FlowDash, MemoryAssetStore
from panel_flowdash._output_cache import is_cached_frame
from panel_flowdash.namespaces import forget_directory, import_directory
from panel_flowdash.registry import build_registry
from tests._helpers.tiles import tile_view as tile

EXAMPLE = Path(__file__).parents[1] / "examples" / "wind_energy"
SEEDS = sorted(p.stem for p in (EXAMPLE / "_dashboards").glob("*.json"))

pytestmark = [
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "turbines.csv.gz").exists(), reason="Example data not available."
    ),
    # Bokeh's ColumnDataSource.from_df, used by Tabulator, still passes inplace=True.
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
]


@pytest.fixture
def project(tmp_path, monkeypatch):
    """The example's package, its ``__init__.py``, with its dashboards stored under *tmp_path*."""
    monkeypatch.setenv("WIND_ENERGY_DB", str(tmp_path / "dashboards.db"))
    forget_directory(EXAMPLE)
    module = import_directory(EXAMPLE)
    yield module
    module.store.close()
    forget_directory(EXAMPLE)


@pytest.fixture
def editor(project):
    store = MemoryAssetStore()
    project.seed_dashboards(store, "demo")
    editor = FlowDash(
        str(EXAMPLE),
        store=store,
        settings_class=project.settings_class,
        propagate_failures=project.propagate_failures,
        **project.editor_options,
    )
    yield editor
    editor.dispose()


def texts(view):
    alerts = [a.title for a in view.select(pn.ui.Alert) if a.visible]
    return [*alerts, *(str(t.object) for t in view.select(pn.ui.Markdown) if t.visible)]


def test_every_module_imports(project):
    registry = build_registry(EXAMPLE)
    components = [e for e in registry.values() if e.metadata.component]
    pages = [e for e in registry.values() if e.metadata.page]
    assert len(components) == 20
    assert {e.app_id for e in pages} == {"Explore/about", "Explore/fleet_growth"}
    for entry in registry.values():
        assert entry.load() is not None, entry.app_id
        assert entry.metadata.description, entry.app_id
        assert entry.metadata.icon, entry.app_id
    roles = {
        e.app_id: set(e.metadata.tags) & {"source", "transform", "view", "widget"}
        for e in components
    }
    assert all(len(r) == 1 for r in roles.values()), roles
    assert registry["Views/raw_export"].metadata.allow_groups == ["analysts"]


def test_pages_render(project):
    registry = build_registry(EXAMPLE)
    for app_id in ("Explore/about", "Explore/fleet_growth"):
        assert isinstance(registry[app_id].load()(), pn.viewable.Viewable)


def test_seeding_is_idempotent(project):
    assert sorted(project.seed_dashboards(MemoryAssetStore(), "demo")) == SEEDS
    # The store the project defines was seeded when its __init__.py ran.
    assert project.seed_dashboards(project.store, "demo") == []
    store = MemoryAssetStore()
    project.seed_dashboards(store, "demo")
    store.rename_asset("demo", "wind-overview", "Renamed")
    assert project.seed_dashboards(store, "demo") == []
    assert store.load_asset("demo", "wind-overview").title == "Renamed"


@pytest.mark.parametrize("asset_id", SEEDS)
def test_seeded_dashboard_loads(editor, asset_id):
    data = json.loads((EXAMPLE / "_dashboards" / f"{asset_id}.json").read_text())
    editor.load(asset_id)

    assert editor._placeholders() == {}
    assert editor._unresolved_edges == []
    assert len(editor.graph.edges) == len(data["edges"])
    assert editor.settings.capacity_unit == data["settings"]["capacity_unit"]
    for instance_id in editor.graph.node_ids:
        assert not editor.graph.get_failures(instance_id).failed, instance_id


def test_overview_summarizes_projects_once_per_selection(editor, project):
    summary = importlib.import_module(f"{project.__name__}.Transforms.project_summary")
    with patch.object(
        summary, "summarize_projects", wraps=summary.summarize_projects
    ) as summarize:
        editor.load("wind-overview")
        assert summarize.call_count == 1
        editor.graph.get_state("years").years = (2005, 2015)
        assert summarize.call_count == 2
        assert editor.graph.get_state("projects").projects["year"].min() >= 2005


def test_showing_the_wind_summaries_reuses_the_port_values(editor, project):
    editor.load("wind-state-deep-dive")
    source = importlib.import_module(f"{project.__name__}.Sources.turbines")
    filters = importlib.import_module(f"{project.__name__}.Transforms.filter_turbines")
    summary = importlib.import_module(f"{project.__name__}.Transforms.project_summary")
    with (
        patch.object(source, "load_turbines", wraps=source.load_turbines) as load,
        patch.object(filters, "_mask", wraps=filters._mask) as mask,
        patch.object(summary, "_capacity_mw", wraps=summary._capacity_mw) as capacity,
        patch.object(pd.DataFrame, "merge", autospec=True, side_effect=pd.DataFrame.merge) as join,
    ):
        for name in ("turbines", "filter", "projects", "join"):
            view = editor._component_instances[name].__panel__()
            assert any("**" in text for text in texts(view))
        assert [f.call_count for f in (load, mask, capacity, join)] == [0, 0, 0, 0]


def test_wind_filter_skips_snapshots_for_no_op_and_slider_changes(project):
    source = importlib.import_module(f"{project.__name__}.Sources.turbines")
    filters = importlib.import_module(f"{project.__name__}.Transforms.filter_turbines")
    rows = source.app().turbines
    view = filters.app(turbines=rows)
    for state in (None, "", "All"):
        view.state = state
        assert view.filtered is rows
    view.years = (2005, 2015)
    selected = view.filtered
    pd.testing.assert_frame_equal(selected, rows[rows.p_year.between(2005, 2015)])
    assert not is_cached_frame(selected)
    summary = view.__panel__()
    view.state = "TX"
    count = (selected.t_state == "TX").sum()
    assert f"**{count:,}** of {len(rows):,} turbines (TX, 2005 to 2015)" in texts(summary)


def test_project_summary_reuses_only_unchanged_public_inputs(project):
    source = importlib.import_module(f"{project.__name__}.Sources.turbines")
    filters = importlib.import_module(f"{project.__name__}.Transforms.filter_turbines")
    summary = importlib.import_module(f"{project.__name__}.Transforms.project_summary")

    def projects(state, complete=False):
        data = source.app(complete_only=complete).turbines
        rows = filters.app(turbines=data, state=state).filtered
        return summary.app(turbines=rows).projects

    with patch.object(summary, "_capacity_mw", wraps=summary._capacity_mw) as compute:
        first = projects("TX")
        expected = first.copy()
        first.iloc[0, 0] = "session edit"
        pd.testing.assert_frame_equal(projects("TX"), expected)
        assert compute.call_count == 1
        assert projects("CA")["state"].unique().tolist() == ["CA"]
        projects("TX", complete=True)
        assert compute.call_count == 3


def test_warm_overview_does_not_bypass_source_permissions(editor, project):
    editor.load("wind-overview")
    assert not editor.graph.get_state("projects").projects.empty
    restricted = FlowDash(
        str(EXAMPLE),
        user="bob",
        authorize_component=lambda entry: entry.app_id != "Sources/turbines",
        settings_class=project.settings_class,
        propagate_failures=project.propagate_failures,
        **project.editor_options,
    )
    try:
        restricted.load_model(editor.to_model())
        assert "turbines" in restricted._placeholders()
        assert not isinstance(restricted.graph.get_state("projects").projects, pd.DataFrame)
    finally:
        restricted.dispose()


def test_project_modes_ignore_missing_values_and_break_ties_alphabetically(project):
    summary = importlib.import_module(f"{project.__name__}.Transforms.project_summary")
    turbines = pd.DataFrame(
        {
            "p_name": ["Hill"] * 6,
            "t_state": ["TX", "CA", "TX", "TX", "TX", "IA"],
            "t_county": ["County"] * 6,
            "p_year": [2020] * 6,
            "case_id": range(6),
            "t_cap": [1100, 1000, 700, 800, 900, 2000],
            "t_manu": pd.array(["Z", None, "A", "Z", None, "B"], dtype="string"),
            "t_model": pd.array(["B", "A", "A", None, None, None], dtype="string"),
        }
    )
    projects = summary.summarize_projects(turbines)
    assert projects["state"].tolist() == ["TX", "IA", "CA"]
    assert projects["manufacturer"].fillna("-").tolist() == ["Z", "B", "-"]
    assert projects["model"].fillna("-").tolist() == ["A", "-", "A"]
    view = summary.app(turbines=turbines)
    pane = view.__panel__()
    assert "**3** projects, **6 MW**" in texts(pane)

    missing = turbines[turbines["t_manu"].isna()]
    assert summary.summarize_projects(missing)["manufacturer"].isna().all()
    view.turbines = turbines.iloc[:0]
    assert "**0** projects, **0 MW**" in texts(pane)
    view.turbines = None
    assert "Waiting for turbines" in texts(pane)


def test_overview_edge_transform_keeps_the_ten_largest_projects(editor):
    editor.load("wind-overview")
    table = editor.graph.get_state("largest").table
    projects = editor.graph.get_state("projects").projects
    assert len(table) == 10
    assert table["capacity_mw"].tolist() == projects["capacity_mw"].nlargest(10).tolist()


def test_map_sends_compact_colors_and_preserves_tooltip_values(project):
    view = build_registry(EXAMPLE)["Views/turbine_map"].load()()
    turbines = pd.DataFrame(
        {
            "xlong": [-102.123456, -99.5],
            "ylat": [45.0, 40.0],
            "p_name": ["One", "Two"],
            "t_manu": [None, "Maker"],
            "p_year": [1990, 2020],
            "t_cap": [None, 4500],
        }
    )
    points = view._points(turbines)
    assert points[["r", "g", "b"]].values.tolist() == [[68, 1, 84], [253, 231, 37]]
    assert points["p_year"].tolist() == [1990, 2020]
    assert points["t_cap"].tolist() == [0, 4500]
    assert [points[c].dtype for c in ("xlong", "ylat")] == [np.float32, np.float32]
    np.testing.assert_allclose(points["xlong"], turbines["xlong"], atol=1e-5)
    np.testing.assert_allclose(points["ylat"], turbines["ylat"], atol=1e-5)
    assert [points[c].dtype.itemsize for c in ("r", "g", "b", "p_year", "t_cap")] == [
        1,
        1,
        1,
        2,
        2,
    ]


def test_deep_dive_waits_for_a_project(editor):
    editor.load("wind-state-deep-dive")
    assert editor.graph.get_state("state").state == "TX"
    assert "Pick a project in the sidebar to see its turbines" in texts(tile(editor, "detail"))

    picker = editor.graph.get_state("project")
    name = editor.graph.get_state("projects").projects["project"].iat[0]
    picker.project = name

    assert editor.graph.get_state("detail").project == name
    assert name in texts(tile(editor, "detail"))


def test_port_types_keep_the_population_and_turbine_tables_apart(editor):
    editor.load("wind-overview")
    population = editor.add_component("Sources/population")
    join = editor.add_component("Transforms/state_join")

    assert "Type mismatch" in editor.connect("turbines", "turbines", join, "population")
    assert editor.connect(population, "population", join, "population") is True
    assert editor.connect("filter", "filtered", join, "turbines") is True
    assert len(editor.graph.get_state(join).by_state) > 40


@pytest.mark.failures
def test_quality_gate_failure_propagates_and_recovers(editor, project):
    editor.load("wind-data-quality")
    picker = editor.graph.get_state("state")

    gate = importlib.import_module(f"{project.__name__}.Transforms.quality_gate")
    with patch.object(gate, "check", wraps=gate.check) as check:
        picker.state = "CT"
        assert check.call_count == 1
    assert "turbines" in editor.graph.get_failures("timeline").failed
    assert isinstance(editor.graph.get_state("status").checked, param.ReactiveError)
    assert any("Selection blocked" in t for t in texts(tile(editor, "status")))

    picker.state = "TX"
    assert not editor.graph.get_failures("timeline").failed
    assert len(editor.graph.get_state("status").checked) > 100


@pytest.mark.parametrize("asset_id", SEEDS)
def test_seeded_cards_do_not_overlap_with_previews(editor, asset_id):
    editor.load(asset_id)
    editor._show_node_previews(True)
    boxes = [
        (node["position"]["x"], node["position"]["y"], node["view"].height)
        for node in editor._flow.nodes
    ]
    for i, (x, y, height) in enumerate(boxes):
        for other_x, other_y, other_height in boxes[i + 1 :]:
            if x == other_x:
                assert y + height <= other_y or other_y + other_height <= y


def test_turbine_map_uses_float32_coordinates(project):
    import numpy as np

    turbine_map = importlib.import_module(f"{project.__name__}.Views.turbine_map")
    turbines = pd.DataFrame(
        {
            "xlong": [-101.25, -97.5],
            "ylat": [35.5, 31.25],
            "p_name": ["North Wind", "South Wind"],
            "t_manu": ["GE", "Vestas"],
            "p_year": [2010, 2021],
            "t_cap": [1500, 3600],
        }
    )
    view = turbine_map.app(turbines=turbines)
    points = view._points(turbines)
    assert points["xlong"].dtype == np.float32
    assert points["ylat"].dtype == np.float32
    assert np.allclose(points["xlong"].to_numpy(), turbines["xlong"].to_numpy(), rtol=1e-6)
    assert np.allclose(points["ylat"].to_numpy(), turbines["ylat"].to_numpy(), rtol=1e-6)
    spec = view._spec()
    state = spec["initialViewState"]
    assert all(np.isfinite([state["longitude"], state["latitude"], state["zoom"]]))
