"""A global filter that only changes the rows a view shows updates the pane on screen in place."""

from __future__ import annotations

import pandas as pd
import pytest
from bokeh.document import Document

from panel_flowdash import DeckGL, Predicate, Table, VegaLite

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
    assert len(pane.object["data"]["values"]) == 1


def test_a_deckgl_filter_sends_the_new_rows_and_clears_stale_highlights():
    view = DeckGL(data=ROWS, spec=POINTS)
    _mounted(view)
    deck = view._pane
    deck.tags = [{"mask": [True, False, False, False]}]

    view.__flowdash_apply_filters__(TEXAS)

    assert view._pane is deck
    assert deck.tags == []
    assert len(deck.object["layers"][0]["data"]) == 2


def test_a_table_filter_returns_to_the_first_page():
    view = Table(data=ROWS, spec={"page_size": 1})
    table, _ = _mounted(view)
    table.page = 3

    view.__flowdash_apply_filters__(TEXAS)

    assert view._container.objects[0] is table
    assert table.page == 1
    assert table.value["state"].tolist() == ["TX", "TX"]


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
