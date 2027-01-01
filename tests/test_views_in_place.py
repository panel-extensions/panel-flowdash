"""A global filter that only changes the rows a view shows updates the pane on screen in place."""

from __future__ import annotations

import pandas as pd
import pytest
from bokeh.document import Document

from panel_flowdash import DeckGL, Predicate, Table, VegaLite
from panel_flowdash.queryable import queryable_frame

ROWS = pd.DataFrame(
    {
        "state": ["TX", "TX", "CA", "NY"],
        "lon": [-97.7, -96.8, -118.2, -74.0],
        "lat": [30.3, 32.8, 34.1, 40.7],
        "capacity": [100.0, 200.0, 150.0, 80.0],
    }
)
BARS = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "state", "type": "nominal"},
        "y": {"field": "capacity", "type": "quantitative"},
    },
}
POINTS = {
    "layers": [
        {
            "@@type": "ScatterplotLayer",
            "getPosition": "@@=[lon, lat]",
            "getRadius": 1000,
        }
    ]
}
TEXAS = {"state": Predicate("state", "in", ("TX",))}
CALIFORNIA = {"state": Predicate("state", "in", ("CA",))}


def _mounted(view):
    """Render *view* into a Document, returning the pane it shows and the Document."""
    doc = Document()
    root = view.__panel__().get_root(doc)
    doc.add_root(root)
    return view._container.objects[0], doc


def _model_ids(doc):
    return {model.id for model in doc.models}


@pytest.mark.parametrize(
    ("cls", "spec"),
    [(VegaLite, BARS), (DeckGL, POINTS), (Table, {})],
    ids=["vegalite", "deckgl", "table"],
)
def test_a_filter_on_the_rows_keeps_the_pane_and_its_models(cls, spec):
    view = cls(data=ROWS, spec=spec)
    pane, doc = _mounted(view)
    before = _model_ids(doc)

    view.__flowdash_apply_filters__(TEXAS)

    assert view._container.objects[0] is pane
    assert len(view._last_frame) == 2
    assert _model_ids(doc) == before

    view.__flowdash_apply_filters__({})

    assert view._container.objects[0] is pane
    assert len(view._last_frame) == 4


def test_a_vegalite_filter_sends_the_new_rows_to_the_chart_on_screen():
    view = VegaLite(data=ROWS, spec=BARS)
    pane, doc = _mounted(view)
    (model,) = [m for m in doc.models if type(m).__name__ == "VegaPlot"]

    view.__flowdash_apply_filters__(CALIFORNIA)

    assert list(model.data_sources["data"].data["state"]) == ["CA"]
    assert view._pane is pane


@pytest.mark.parametrize("fixed_camera", [False, True], ids=["auto_fit", "fixed_camera"])
def test_a_deckgl_filter_sends_the_new_rows_to_the_map_on_screen(fixed_camera):
    spec = (
        {**POINTS, "initialViewState": {"longitude": -97, "latitude": 31, "zoom": 4}}
        if fixed_camera
        else POINTS
    )
    view = DeckGL(data=ROWS, spec=spec)
    _, doc = _mounted(view)
    deck = view._pane
    (model,) = [m for m in doc.models if type(m).__name__ == "DeckGLPlot"]

    view.__flowdash_apply_filters__(TEXAS)

    assert view._pane is deck
    assert list(model.data_sources[0].data["lon"]) == [-97.7, -96.8]


@pytest.mark.parametrize("cleared", [False, True], ids=["active", "cleared"])
def test_a_map_that_showed_linked_highlights_is_built_again_for_new_rows(cleared):
    # The browser replaced its layers with highlighted copies, which Panel no
    # longer updates from the column sources.
    view = DeckGL(data=ROWS, spec=POINTS)
    pane, _ = _mounted(view)
    view._highlight([Predicate("lon", "gt", -100.0)], None)
    assert view._pane.tags
    if cleared:
        view._highlight([], None)
        assert view._pane.tags == []

    view.__flowdash_apply_filters__(TEXAS)

    assert view._container.objects[0] is not pane
    assert list(view._pane._columns["lon"]) == [-97.7, -96.8]


@pytest.mark.parametrize(
    "spec",
    [
        {"layers": [*POINTS["layers"], {**POINTS["layers"][0], "getRadius": 5}]},
        {"layers": [{**POINTS["layers"][0], "@@type": "HeatmapLayer"}]},
        {**POINTS, "tooltip": False},
    ],
    ids=["layers", "kind", "tooltip"],
)
def test_a_new_map_structure_on_the_same_basemap_builds_a_new_map(spec):
    view = DeckGL(data=ROWS, spec=POINTS)
    pane, _ = _mounted(view)

    view.spec = spec

    assert view._container.objects[0] is not pane


def test_a_datashaded_map_releases_the_deckgl_map(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    import panel as pn

    class FakePointMap:
        @staticmethod
        def reader(view, spec, queryable, schema):
            return queryable_frame

        def __init__(self, view, spec, frame):
            self.pane = pn.ui.Column()
            self.layout = pn.ui.Column(self.pane)
            self.data = SimpleNamespace(frame=frame)

    # The real module needs the optional panel-flowdash[points] extra.
    fake = ModuleType("panel_flowdash.views._points")
    fake.PointMap = FakePointMap
    monkeypatch.setitem(sys.modules, "panel_flowdash.views._points", fake)
    view = DeckGL(data=ROWS, spec=POINTS)
    _mounted(view)
    assert view._wrapper is not None

    view.spec = {"layers": [{"@@type": "DatashaderLayer", "getPosition": "@@=[lon, lat]"}]}

    assert isinstance(view._points, FakePointMap), view._error
    assert view._wrapper is None


def test_a_table_filter_returns_to_the_first_page():
    view = Table(data=ROWS, spec={"page_size": 1})
    table, _ = _mounted(view)
    table.page = 3

    view.__flowdash_apply_filters__(TEXAS)

    assert view._container.objects[0] is table
    assert table.page == 1
    assert table.value["state"].tolist() == ["TX", "TX"]


def test_a_table_with_new_columns_is_built_again_under_a_live_sorter():
    view = Table(data=ROWS, spec={"page_size": 2})
    table, _ = _mounted(view)
    table.sorters = [{"field": "capacity", "dir": "desc"}]
    table.header_filters = True

    view.data = pd.DataFrame({"other": [1, 2, 3]})

    shown = view._container.objects[0]
    assert shown is not table
    assert view._rendered is shown
    assert shown.value.columns.tolist() == ["other"]


def _categorical(values):
    return pd.DataFrame({"a": pd.Categorical(values), "b": [1, 2, 3]})


@pytest.mark.parametrize(
    "first, second, live",
    [
        (
            _categorical(["abc", "ab", "b"]),
            _categorical([1, 2, 3]),
            {"filters": [{"field": "a", "type": "like", "value": "a"}]},
        ),
        (
            pd.DataFrame({"a": ["abc", "ab", "b"]}, dtype=object),
            pd.DataFrame({"a": [1, 2, 3]}, dtype=object),
            {"filters": [{"field": "a", "type": "like", "value": "a"}]},
        ),
        (
            pd.DataFrame({"a": [1, 2, 3]}),
            pd.DataFrame({"a": [1, 2, 3]}, index=pd.Index([0, 1, 2], name="None")),
            {"sorters": [{"field": "index", "dir": "asc"}]},
        ),
    ],
    ids=["categorical", "object", "index-name"],
)
def test_a_table_with_incompatible_values_is_built_again_under_a_live_query(first, second, live):
    view = Table(data=first, spec={"page_size": 2})
    table, _ = _mounted(view)
    table.show_index = True
    for name, value in live.items():
        setattr(table, name, value)

    view.data = second

    shown = view._container.objects[0]
    assert shown is not table
    assert shown.value.equals(second)


def test_a_table_of_numbers_keeps_its_live_sorter_across_filters():
    view = Table(data=ROWS[["lon", "capacity"]], spec={"page_size": 2})
    table, _ = _mounted(view)
    table.sorters = [{"field": "capacity", "dir": "desc"}]

    view.data = ROWS[["lon", "capacity"]].iloc[:3]

    assert view._container.objects[0] is table
    assert table.sorters == [{"field": "capacity", "dir": "desc"}]


def test_a_vegalite_chart_with_row_masks_is_built_again_for_new_rows():
    # Shape and mask predicates are matched to rows in the browser and not
    # recomputed when only the rows change.
    view = VegaLite(data=ROWS, spec=BARS)
    pane, _ = _mounted(view)
    pane.shapes = ({"op": "mask", "values": [True, False, True, False]},)

    view.__flowdash_apply_filters__(TEXAS)

    assert view._container.objects[0] is not pane


def test_a_new_spec_builds_a_new_pane():
    view = VegaLite(data=ROWS, spec=BARS)
    pane, _ = _mounted(view)

    view.spec = {**BARS, "mark": "point"}

    assert view._container.objects[0] is not pane


def test_a_new_basemap_builds_a_new_map():
    view = DeckGL(data=ROWS, spec=POINTS)
    pane, _ = _mounted(view)

    view.spec = {**POINTS, "mapStyle": "https://example.com/style.json"}

    assert view._container.objects[0] is not pane


def test_a_chart_emptied_by_a_filter_is_built_again_once_it_has_rows():
    view = VegaLite(data=ROWS, spec=BARS)
    pane, _ = _mounted(view)

    view.__flowdash_apply_filters__({"state": Predicate("state", "in", ("WA",))})
    placeholder = view._container.objects[0]
    assert placeholder is not pane
    view.__flowdash_apply_filters__({})

    shown = view._container.objects[0]
    assert shown is not placeholder
    assert type(shown).__name__ == "_LinkedVega"
    assert len(view._last_frame) == 4


def test_a_brush_the_filtered_chart_cannot_restore_builds_it_again():
    view = VegaLite(
        data=ROWS,
        spec={
            **BARS,
            "params": [{"name": "brush", "select": {"type": "point", "fields": ["state"]}}],
        },
    )
    pane, _ = _mounted(view)
    view._link.value = view._link.value.__class__(
        source="v", predicates=(Predicate("state", "in", ("TX",)),)
    )
    # A selection value on the link that the pane's own selection does not hold.
    assert not view._link.value.empty

    view.__flowdash_apply_filters__(CALIFORNIA)

    assert view._container.objects[0] is not pane


def test_a_brush_stays_on_the_chart_updated_in_place():
    spec = {
        "mark": "point",
        "encoding": {"x": {"field": "capacity", "type": "quantitative"}},
        "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
    }
    view = VegaLite(data=ROWS, spec=spec)
    first, _ = _mounted(view)
    first.selection.brush = {"capacity": [90, 210]}
    brushed = view.selection
    # The first change writes the brush into the spec, so the chart starts with it.
    view.__flowdash_apply_filters__(TEXAS)
    pane = view._container.objects[0]
    assert pane.object["params"][0]["value"] == {"x": [90, 210]}

    view.__flowdash_apply_filters__({})

    assert view._container.objects[0] is pane
    assert pane.selection.brush == {"capacity": [90, 210]}
    assert view.selection == brushed
    assert not brushed.empty
