"""The bundled NOAA snapshot and the dashboard served from it."""

import runpy
import sys
from pathlib import Path

import pandas as pd
import pytest

from panel_flowdash import FlowDash
from panel_flowdash.agent import validate_dashboard
from panel_flowdash.command.serve import _load_project_init, _project_options
from panel_flowdash.export import export_report

EXAMPLE = Path(__file__).parents[1] / "examples" / "climate"


@pytest.fixture
def editor(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIMATE_DB", str(tmp_path / "assets.db"))
    monkeypatch.syspath_prepend(str(EXAMPLE))
    project = _load_project_init(EXAMPLE, None)
    editor = FlowDash(str(EXAMPLE), store=project.store, notifications=False)
    try:
        editor.load("city-climate")
        yield editor
    finally:
        editor.dispose()
        project.store.close()
        sys.modules.pop("Sources.climate", None)
        sys.modules.pop("Sources", None)


def test_daily_thresholds_and_missing_readings():
    summarize = runpy.run_path(str(EXAMPLE / "_data" / "fetch_data.py"))["summarize"]
    dates = pd.date_range("1961-01-01", "2026-12-31")
    daily = pd.DataFrame({"DATE": dates.strftime("%Y%m%d"), "DATA_VALUE": 0, "Q_FLAG": None})
    high, low, rain = daily.copy(), daily.copy(), daily.copy()
    high.loc[:2, "DATA_VALUE"] = [300, 299, 320]
    high.loc[2, "Q_FLAG"] = "I"
    low.loc[:2, "DATA_VALUE"] = [200, -1, 200]
    rain.loc[:1, "DATA_VALUE"] = [10, 9]
    rain.loc[365:390, "DATA_VALUE"] = -9999
    high.loc[dates.year == 2025, "DATA_VALUE"] = 20
    annual, monthly = summarize({"TMAX": high, "TMIN": low, "PRCP": rain})
    assert (
        annual.iloc[0][["hot_days", "warm_nights", "frost_days", "wet_days"]].tolist() == [1] * 4
    )
    assert annual.days.iat[0] == 364
    assert pd.isna(annual.wet_days.iat[1])
    assert annual.year.max() == monthly.year.max() == 2025
    assert monthly.anomaly.iat[-1] == pytest.approx(1.0)


def test_climate_snapshot():
    annual = pd.read_parquet(EXAMPLE / "_data" / "annual.parquet")
    monthly = pd.read_parquet(EXAMPLE / "_data" / "monthly.parquet")
    assert annual.city.nunique() == 60
    assert annual.year.min() == 1961 and annual.year.max() == 2025
    assert annual.days.min() >= 350
    assert annual.groupby("city").size().min() >= 63
    assert not monthly.duplicated(["city", "year", "month"]).any()
    normal = monthly[monthly.year <= 1990].groupby(["city", "month"]).anomaly.mean()
    assert normal.abs().max() < 0.0001
    by_year = monthly.groupby(["city", "year"]).anomaly
    assert by_year.size().eq(12).all()
    yearly = annual.set_index(["city", "year"]).anomaly
    pd.testing.assert_series_equal(yearly.sort_index(), by_year.mean(), atol=0.0001, rtol=0)


def test_city_climate_validates_and_loads(editor):
    yaml = (EXAMPLE / "_dashboards" / "city-climate.yaml").read_text(encoding="utf-8")
    assert validate_dashboard(yaml, editor.component_specs) == []
    assert not editor._placeholders()
    assert not editor._unresolved_edges
    assert len(editor.graph.edges) == 8
    for node in editor.graph.node_ids:
        assert not editor.graph.get_failures(node).failed, node
    for node in ["map", "years", "heat", "months"]:
        view = editor.node_component(node)
        assert not view._error
        assert view._pane is not None
        assert view.truncation_note is None


def test_city_climate_sessions_have_independent_outputs_and_options(editor):
    first = editor.graph.get_state("climate")
    annual, stations = first.annual.copy(), first.stations.copy()
    cities = sorted(stations.city.unique())
    first.annual.loc[:, "city"] = "private"
    first.stations.loc[:, "city"] = "private"

    other = FlowDash(str(EXAMPLE), store=editor.store, notifications=False)
    try:
        other.load("city-climate")
        second = other.graph.get_state("climate")
        pd.testing.assert_frame_equal(second.annual, annual)
        pd.testing.assert_frame_equal(second.stations, stations)
        assert other._global_filters.options("city") == cities
    finally:
        other.dispose()


def test_city_and_period_filter_the_headlines(editor):
    editor.set_filter_value("region", ["Europe"])
    editor.set_filter_value("city", ["Berlin"])
    editor.set_filter_value("year", [2024, 2024])
    stations = editor.node_component("map")._pane.get_root().data_sources[0].data
    assert list(stations["city"]) == ["Berlin"]
    assert stations["trend"][0] == pytest.approx(0.38)
    assert editor.node_component("hot")._resolved_value() == 20
    assert editor.node_component("anomaly")._resolved_value() == pytest.approx(2.8603)


def test_climate_report(editor):
    pytest.importorskip("vl_convert")
    text = export_report(editor, "md").data.decode()
    assert "1.63 °C warmer" in text
    assert "14.6 more warm nights" in text
    assert "**Reno**: +3.12 °C" in text
    assert "could not be drawn" not in text
    assert "{{" not in text


def test_starter_questions_ask_about_cities_in_the_snapshot(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIMATE_DB", str(tmp_path / "assets.db"))
    project = _load_project_init(EXAMPLE, None)
    try:
        options = _project_options(project, EXAMPLE)
    finally:
        project.store.close()
    questions = options["suggest_questions"]([])
    assert options["agent_starters"](None) == questions[:3]
    cities = set(pd.read_csv(EXAMPLE / "_data" / "stations.csv").city)
    named = [city for question in questions for city in cities if city in question]
    assert named == ["Berlin", "Phoenix", "Madrid"]
