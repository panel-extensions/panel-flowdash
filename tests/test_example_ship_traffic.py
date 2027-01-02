"""The committed AIS sample, the derived tables and the dashboards served from them."""

import importlib
import io
import runpy
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from panel_flowdash import FlowDash
from panel_flowdash.agent import validate_dashboard
from panel_flowdash.command.serve import _load_project_init
from panel_flowdash.export import export_report
from panel_flowdash.namespaces import forget_directory
from tests._helpers.collect import collect_garbage

pytest.importorskip("duckdb")

EXAMPLE = Path(__file__).parents[1] / "examples" / "ship_traffic"
DATA = EXAMPLE / "_data"
DASHBOARDS = sorted(path.stem for path in (EXAMPLE / "_dashboards").glob("*.yaml"))


@pytest.fixture
def fetch():
    return runpy.run_path(str(DATA / "fetch_data.py"))


@pytest.fixture
def project(monkeypatch, tmp_path):
    pytest.importorskip("datashader_rs")
    pytest.importorskip("panel_deckgl")
    from panel_flowdash.views import _points

    monkeypatch.setattr(_points, "_layer_module", lambda _: "data:text/javascript,")
    monkeypatch.setenv("SHIP_TRAFFIC_DB", str(tmp_path / "assets.db"))
    # Without downloaded days the source reads the committed sample.
    monkeypatch.setenv("SHIP_TRAFFIC_DATA", str(tmp_path / "full"))
    forget_directory(EXAMPLE)
    project = _load_project_init(EXAMPLE, None)
    yield project
    project.store.close()
    forget_directory(EXAMPLE)


def _ais(project):
    return importlib.import_module(f"{project.__name__}.Sources.ais")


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


@pytest.mark.parametrize("wkb_type", [pa.binary(), pa.large_binary()])
def test_reduce_day_reads_wkb_points_and_drops_invalid_rows(fetch, tmp_path, wkb_type):
    import pyarrow.parquet as pq
    import shapely

    lon = [-76.5, 0.0, -74.0, -118.2, -75.0]
    lat = [39.2, 0.0, 40.6, 91.0, 38.0]
    table = pa.table(
        {
            "mmsi": pa.array([367513050, 338322293, 12345, 366999999, None], pa.int32()),
            "base_date_time": pa.array(pd.to_datetime(["2024-03-26 01:28:00"] * 5)),
            "sog": pa.array([12.5, 0.0, 3.0, 102.3, 1.0], pa.float32()),
            "vessel_type": pa.array([70, 37, 52, None, 70], pa.int32()),
            "geometry": pa.array(shapely.to_wkb(shapely.points(lon, lat)), wkb_type),
        }
    )
    pq.write_table(table, tmp_path / "day.parquet")
    day = fetch["reduce_day"](tmp_path / "day.parquet")
    # (0, 0), a short or missing MMSI and latitude 91 are dropped.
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


def test_visits_without_any_port_call(fetch):
    ports = pd.DataFrame(
        [{"port": "Baltimore", "west": -77.0, "south": 39.0, "east": -76.0, "north": 40.0}]
    )
    positions = pd.DataFrame(
        {"lon": [-74.0], "lat": [40.6], "time": pd.to_datetime(["2024-03-25"]), "sog": [0.0]}
    ).assign(vessel=pd.Categorical(["Cargo"], dtype=fetch["VESSEL"]), vessel_id=7)
    stays = fetch["visits"](positions, ports)
    assert stays.empty and "hours" in stays.columns


class _Response(io.BytesIO):
    def __init__(self, body, status=200, length=None):
        super().__init__(body)
        self.status = status
        self.headers = {"Content-Length": str(len(body) if length is None else length)}


def test_download_resumes_and_keeps_only_complete_files(fetch, tmp_path, monkeypatch):
    import urllib.error
    from email.message import Message

    download = fetch["download"]
    target = tmp_path / "day.parquet"
    part = target.with_suffix(".part")
    replies = []
    monkeypatch.setattr(fetch["urllib"].request, "urlopen", lambda r, timeout: replies.pop(0)(r))

    # A connection that drops mid-stream leaves the part for the next run.
    replies.append(lambda r: _Response(b"abc", length=6))
    with pytest.raises(OSError, match="ended early"):
        download("https://example.org/day", target)
    assert part.read_bytes() == b"abc" and not target.exists()

    requested = []
    replies.append(lambda r: requested.append(r.headers["Range"]) or _Response(b"def", status=206))
    download("https://example.org/day", target)
    assert requested == ["bytes=3-"] and target.read_bytes() == b"abcdef"

    def unsatisfiable(total):
        def reply(r):
            headers = Message()
            headers["Content-Range"] = f"bytes */{total}"
            raise urllib.error.HTTPError(r.full_url, 416, "Range Not Satisfiable", headers, None)

        return reply

    # A part that already holds the whole file is kept; a stale one is downloaded again.
    part.write_bytes(b"abcdef")
    replies.append(unsatisfiable(6))
    download("https://example.org/day", target)
    assert target.read_bytes() == b"abcdef" and not part.exists()
    part.write_bytes(b"stale part")
    replies.extend([unsatisfiable(6), lambda r: _Response(b"fresh!")])
    download("https://example.org/day", target)
    assert target.read_bytes() == b"fresh!" and not replies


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
    assert list(map_view._points.data.categories) == [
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


def test_sessions_share_the_map_columns(load):
    from panel_flowdash import Predicate, Selection

    first, second = (load("us-waters").node_component("map") for _ in range(2))
    assert first._points.data.points is second._points.data.points
    first.selection = Selection((Predicate("vessel", "in", ("Cargo",)),), first.node_id())
    assert first._points.data.mask is not None
    assert second._points.data.mask is None


def test_closing_a_session_frees_its_shared_columns(load, monkeypatch):
    from panel_flowdash.views import _points

    store = _points._PointStore()
    monkeypatch.setattr(_points, "_store", store)
    editor = load("us-waters")
    assert store._live and store.reserved > 0
    editor.dispose()
    collect_garbage()
    assert not store._live and store.reserved == 0


def test_baltimore_report(project, load):
    pytest.importorskip("vl_convert")
    editor = load("baltimore")
    text = export_report(editor, "md").data.decode()
    daily = pd.read_parquet(DATA / "daily.parquet")
    assert f"**{daily[daily.port == 'All US waters'].positions.sum():,} AIS positions**" in text
    assert "**Philadelphia** gained the most" in text
    harbour = pd.read_parquet(DATA / "baltimore.parquet")
    ais = _ais(project)
    assert f"{ais.above_bridge(harbour):.0%} of their reports after the collapse" in text
    assert "could not be drawn" not in text
    assert "{{" not in text


def test_above_bridge_counts_commercial_reports_after_the_collapse(project):
    ais = _ais(project)

    harbour = pd.DataFrame(
        {
            "lon": [-76.6, -76.6, -76.4, -76.6, -76.4],
            "vessel": ["Cargo", "Tanker", "Cargo", "Pleasure", "Cargo"],
            "period": ["After", "After", "After", "After", "Before"],
        }
    )
    assert ais.above_bridge(harbour) == pytest.approx(2 / 3)


def test_sources_read_downloaded_days_and_paths_with_quotes(project, tmp_path, monkeypatch):
    import duckdb

    ais = _ais(project)

    sample = tmp_path / "it's the sample"
    sample.mkdir()
    for name in ("positions.parquet", "baltimore.parquet"):
        (sample / name).write_bytes((DATA / name).read_bytes())
    monkeypatch.setattr(ais, "DATA", sample)
    monkeypatch.setattr(ais, "FULL", tmp_path / "it's empty")
    positions, harbour, full = ais.relations(duckdb.connect())
    assert not full
    assert positions.count("*").fetchall()[0][0] == len(
        pd.read_parquet(DATA / "positions.parquet")
    )
    assert harbour.count("*").fetchall()[0][0] == len(pd.read_parquet(DATA / "baltimore.parquet"))

    days = tmp_path / "it's downloaded"
    days.mkdir()
    frame = pd.DataFrame(
        {
            "lon": np.array([-76.5, -76.4, -74.0], np.float32),
            "lat": np.array([39.2, 39.25, 40.6], np.float32),
            "date": pd.to_datetime(["2024-03-25", "2024-03-26", "2024-03-26"]).date,
            "vessel": ["Cargo", "Tanker", "Tug and tow"],
            "vessel_id": np.array([1, 2, 3], np.int32),
            "sog": np.array([0.5, 12.0, 4.0], np.float32),
        }
    )
    frame.iloc[:1].to_parquet(days / "positions-2024-03-25.parquet")
    frame.iloc[1:].to_parquet(days / "positions-2024-03-26.parquet")
    monkeypatch.setattr(ais, "FULL", days)
    positions, harbour, full = ais.relations(duckdb.connect())
    assert full
    rows = positions.order("vessel_id").fetchdf()
    assert rows.vessel_id.tolist() == [1, 2, 3]
    assert rows.speed.isna().tolist() == [True, False, False]
    assert rows.under_way.tolist() == [0, 1, 1]
    # Only the two Baltimore reports fall in the harbour window, split by the collapse.
    harbour = harbour.order("vessel_id").fetchdf()
    assert harbour.vessel_id.tolist() == [1, 2]
    assert harbour.period.tolist() == ["Before", "After"]


@pytest.mark.parametrize("days", [1, 3])
@pytest.mark.parametrize(("name", "node"), [("us-waters", "days"), ("baltimore", "harbour_days")])
def test_daily_bars_are_visible_for_any_number_of_days(name, node, days):
    vlc = pytest.importorskip("vl_convert")
    import re

    import yaml

    dashboard = yaml.safe_load(
        (EXAMPLE / "_dashboards" / f"{name}.yaml").read_text(encoding="utf-8")
    )
    dates = [f"2025-03-{26 + day}" for day in range(days)]
    spec = {
        **dashboard["nodes"][node]["config"]["spec"],
        "data": {"values": [{"date": date} for date in dates for _ in range(5)]},
        "width": 400,
        "height": 140,
    }
    svg = vlc.vegalite_to_svg(spec)
    bars = re.findall(r'aria-roledescription="bar" d="M[\d.\-]+,[\d.\-]+h([\d.]+)v', svg)
    assert len(bars) == days
    assert all(8 <= float(width) <= 48 for width in bars), bars
