"""The committed AIS sample, the derived tables and the dashboards served from them."""

import runpy
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from panel_flowdash import FlowDash
from panel_flowdash.agent import validate_dashboard
from panel_flowdash.command.serve import _load_project_init
from panel_flowdash.export import export_report

pytest.importorskip("duckdb")

EXAMPLE = Path(__file__).parents[1] / "examples" / "ship_traffic"
DATA = EXAMPLE / "_data"
DASHBOARDS = sorted(path.stem for path in (EXAMPLE / "_dashboards").glob("*.yaml"))


@pytest.fixture
def fetch():
    return runpy.run_path(str(DATA / "fetch_data.py"))


@pytest.fixture
def project(monkeypatch, tmp_path):
    from panel_flowdash.views import _points

    pytest.importorskip("datashader_rs")
    monkeypatch.setattr(_points, "_layer_module", lambda _: "data:text/javascript,")
    monkeypatch.setenv("SHIP_TRAFFIC_DB", str(tmp_path / "assets.db"))
    # Without downloaded days the source reads the committed sample.
    monkeypatch.setenv("SHIP_TRAFFIC_DATA", str(tmp_path / "full"))
    monkeypatch.syspath_prepend(str(EXAMPLE))
    project = _load_project_init(EXAMPLE, None)
    yield project
    project.store.close()
    sys.modules.pop("Sources.ais", None)
    sys.modules.pop("Sources", None)


@pytest.fixture
def load(project):
    editors = []

    def load(name):
        editor = FlowDash(str(EXAMPLE), store=project.store, notifications=False)
        editors.append(editor)
        editor.load(name)
        return editor

    yield load
    for editor in editors:
        editor.dispose()


def test_window_is_centred_on_the_collapse(fetch):
    days = fetch["window"](30)
    assert str(days[0]) == "2024-03-11" and str(days[-1]) == "2024-04-09"
    assert days.index(fetch["COLLAPSE"]) == 15
    assert fetch["COLLAPSE"] in fetch["window"](1)


def test_vessel_groups_and_pseudonyms(fetch):
    groups = fetch["vessel_group"]([70, 79, 80, 60, 31, 52, 30, 37, 36, 50, None, 0, 1012])
    assert list(groups) == [
        "Cargo",
        "Cargo",
        "Tanker",
        "Passenger",
        "Tug and tow",
        "Tug and tow",
        "Fishing",
        "Pleasure",
        "Pleasure",
        "Other",
        "Unknown",
        "Unknown",
        "Unknown",
    ]
    ids = fetch["vessel_id"](np.array([367513050, 367513050, 338322293]))
    assert ids.dtype == np.int32 and (ids >= 0).all()
    assert ids[0] == ids[1] != ids[2]
    assert 367513050 not in ids


def test_reduce_day_reads_wkb_points_and_drops_invalid_rows(fetch, tmp_path):
    import pyarrow.parquet as pq
    import shapely

    lon = [-76.5, 0.0, -74.0, -118.2]
    lat = [39.2, 0.0, 40.6, 91.0]
    table = pa.table(
        {
            "mmsi": pa.array([367513050, 338322293, 12345, 366999999], pa.int32()),
            "base_date_time": pa.array(pd.to_datetime(["2024-03-26 01:28:00"] * 4)),
            "sog": pa.array([12.5, 0.0, 3.0, 102.3], pa.float32()),
            "vessel_type": pa.array([70, 37, 52, None], pa.int32()),
            "geometry": shapely.to_wkb(shapely.points(lon, lat)),
        }
    )
    pq.write_table(table, tmp_path / "day.parquet")
    day = fetch["reduce_day"](tmp_path / "day.parquet")
    # (0, 0), a short MMSI and latitude 91 are dropped.
    assert len(day) == 1
    row = day.iloc[0]
    assert (row.lon, row.lat) == pytest.approx((-76.5, 39.2))
    assert row.vessel == "Cargo" and row.sog == pytest.approx(12.5)
    assert row.date == pd.Timestamp("2024-03-26")
    assert day.lon.dtype == np.float32


def test_visits_split_on_gaps_and_drop_short_stays(fetch):
    ports = pd.DataFrame(
        [{"port": "Baltimore", "west": -77.0, "south": 39.0, "east": -76.0, "north": 40.0}]
    )
    times = pd.to_datetime(
        ["2024-03-25 00:00", "2024-03-25 03:00", "2024-03-25 10:00", "2024-03-25 10:30"]
    )
    positions = pd.DataFrame(
        {
            "lon": -76.5,
            "lat": 39.2,
            "time": times,
            "sog": [0.0, 0.2, 5.0, 4.0],
            "vessel": pd.Categorical(["Cargo"] * 4, dtype=fetch["VESSEL"]),
            "vessel_id": 7,
        }
    )
    stays = fetch["visits"](positions, ports)
    # A gap over three hours ends a stay, and the half-hour stay is too short to count.
    assert stays.hours.tolist() == [3.0]
    assert stays.stopped.tolist() == [100.0]
    assert stays.period.tolist() == ["Before"]


def test_committed_tables():
    files = [*DATA.glob("*.parquet"), *DATA.glob("*.csv")]
    assert sum(path.stat().st_size for path in files) < 10_000_000
    positions = pd.read_parquet(DATA / "positions.parquet")
    assert {"lon", "lat", "date", "sog", "vessel", "vessel_id"} <= set(positions.columns)
    assert positions.lon.dtype == np.float32
    assert positions.vessel.nunique() == 8
    assert not positions.duplicated(["vessel_id", "date", "lon", "lat"]).all()
    daily = pd.read_parquet(DATA / "daily.parquet")
    assert daily.date.nunique() == 30
    assert set(daily.port) == {"All US waters", *pd.read_csv(DATA / "ports.csv").port}
    calls = pd.read_parquet(DATA / "visits.parquet")
    assert calls.hours.min() >= 2
    assert set(calls.period) == {"Before", "After"}
    harbour = pd.read_parquet(DATA / "baltimore.parquet")
    assert harbour.date.nunique() == 30


@pytest.mark.parametrize("name", DASHBOARDS)
def test_dashboards_validate_and_load(load, name):
    editor = load(name)
    yaml = (EXAMPLE / "_dashboards" / f"{name}.yaml").read_text(encoding="utf-8")
    assert validate_dashboard(yaml, editor.component_specs) == []
    assert not editor._placeholders()
    assert not editor._unresolved_edges
    for node in editor.graph.node_ids:
        assert not editor.graph.get_failures(node).failed, node
        view = editor.node_component(node)
        if hasattr(view, "_error"):
            assert not view._error, (node, view._error)
            assert view.truncation_note is None, node


def test_map_box_selects_kpis_and_charts(load):
    from panel_flowdash import Predicate, Selection

    editor = load("us-waters")
    map_view = editor.node_component("map")
    # The source's ENUM sets the legend order and so the colours.
    assert map_view._points.data.categories == [
        "Cargo",
        "Tanker",
        "Passenger",
        "Tug and tow",
        "Fishing",
        "Pleasure",
        "Other",
        "Unknown",
    ]
    total = editor.node_component("positions_count")._resolved_value()
    box = Selection(
        (Predicate("lon", "range", (-76.65, -76.25)), Predicate("lat", "range", (39.05, 39.32))),
        source=map_view.node_id(),
    )
    map_view.selection = box
    selected = editor.node_component("positions_count")._resolved_value()
    assert 0 < selected < total
    positions = pd.read_parquet(DATA / "positions.parquet")
    inside = positions.lon.between(-76.65, -76.25) & positions.lat.between(39.05, 39.32)
    assert selected == inside.sum()


def test_baltimore_report(load):
    pytest.importorskip("vl_convert")
    editor = load("baltimore")
    text = export_report(editor, "md").data.decode()
    daily = pd.read_parquet(DATA / "daily.parquet")
    assert f"**{daily[daily.port == 'All US waters'].positions.sum():,} AIS positions**" in text
    assert "**Philadelphia** gained the most" in text
    harbour = pd.read_parquet(DATA / "baltimore.parquet")
    ais = sys.modules["Sources.ais"]
    assert f"{ais.above_bridge(harbour):.0%} of their reports after the collapse" in text
    assert "could not be drawn" not in text
    assert "{{" not in text


def test_above_bridge_counts_commercial_reports_after_the_collapse(project):
    from Sources import ais

    harbour = pd.DataFrame(
        {
            "lon": [-76.6, -76.6, -76.4, -76.6, -76.4],
            "vessel": ["Cargo", "Tanker", "Cargo", "Pleasure", "Cargo"],
            "period": ["After", "After", "After", "After", "Before"],
        }
    )
    assert ais.above_bridge(harbour) == pytest.approx(2 / 3)
