"""Views updated in place by a global filter show exactly the filtered rows in the browser."""

from __future__ import annotations

import threading

import pandas as pd
import panel as pn
import pytest

from panel_flowdash import DeckGL, Predicate, Selection, VegaLite
from panel_flowdash.geometry import Box

from .util import serve_component

pytestmark = pytest.mark.ui

ROWS = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0], "y": [1.0, 2.0, 3.0, 4.0]})
POINTS = {
    "layers": [{"@@type": "ScatterplotLayer", "getPosition": "@@=[x, y]", "getRadius": 1000}],
    "initialViewState": {"longitude": 2.5, "latitude": 2.5, "zoom": 5},
}
SCATTER = {
    "mark": "point",
    "encoding": {
        "x": {"field": "x", "type": "quantitative"},
        "y": {"field": "y", "type": "quantitative"},
    },
}

LIVE = """(type) => [...Bokeh.documents[0].all_models].find(
  m => m.type.endsWith(type) && Bokeh.index.find_one_by_id(m.id))"""
SYMBOLS = f"""() => {{
  const view = Bokeh.index.find_one_by_id(({LIVE})('VegaPlot').id).vega_view
  const out = []
  const walk = node => {{
    if (node.marktype === 'symbol') {{
      for (const item of node.items) out.push([item.datum.x, item.opacity ?? 1, item.fillOpacity ?? null])
    }}
    for (const child of node.items ?? []) if (child.items) walk(child)
  }}
  walk(view.scenegraph().root)
  return out.sort()
}}"""
LAYER_ROWS = f"""() => ({LIVE})('DeckGLPlot').layers[0].data.map(row => row.x).sort()"""


def _on_server(view, apply):
    """Run *apply* on the server with the session's document locked, as a user event would."""
    (model, _), *_ = view._container._models.values()
    done = threading.Event()

    def run():
        try:
            apply()
        finally:
            done.set()

    model.document.add_next_tick_callback(run)
    assert done.wait(10)


def _peer(*predicates):
    return [Selection(source="peer", predicates=predicates)]


@pytest.mark.parametrize("cleared", [False, True], ids=["active", "cleared"])
def test_a_filtered_map_draws_only_the_filtered_rows_after_a_brush(page, cleared):
    view = DeckGL(data=ROWS, spec=POINTS)
    serve_component(page, pn.ui.Column(view, width=500, height=400))
    page.wait_for_function(f"({LAYER_ROWS})().length === 4", timeout=20000)

    _on_server(view, lambda: view.__flowdash_apply_selections__(_peer(Predicate("x", "gt", 2.0))))
    page.wait_for_function(
        "[...Bokeh.documents[0].all_models].some(m => m.type.endsWith('DeckGLPlot') && m.tags.length)",
        timeout=10000,
    )
    if cleared:
        _on_server(view, lambda: view.__flowdash_apply_selections__([]))
        page.wait_for_function(
            "[...Bokeh.documents[0].all_models].every(m => !m.type.endsWith('DeckGLPlot') || !m.tags.length)",
            timeout=10000,
        )

    _on_server(view, lambda: view.__flowdash_apply_filters__({"x": Predicate("x", "le", 2.0)}))

    # The first layer holds every row; an active brush adds a highlighted copy.
    page.wait_for_function(f"JSON.stringify(({LAYER_ROWS})()) === '[1,2]'", timeout=10000)


@pytest.mark.parametrize("filtered", [True, False], ids=["filter", "highlight"])
def test_a_widened_filter_shows_every_row_under_a_lasso(page, filtered):
    view = VegaLite(data=ROWS, spec=SCATTER, filter_selections=filtered)
    serve_component(page, pn.ui.Column(view, width=500, height=400))
    lasso = _peer(Predicate("x", "within", Box(0, 0, 5, 5), y="y"))
    _on_server(view, lambda: view.__flowdash_apply_filters__({"x": Predicate("x", "gt", 2.0)}))
    _on_server(view, lambda: view.__flowdash_apply_selections__(lasso))
    page.wait_for_function(
        "() => [...Bokeh.documents[0].all_models].some(m => (m.tags || []).some(t => t && t.op === 'within'))",
        timeout=10000,
    )

    def widen():
        with pn.io.hold():
            view.__flowdash_apply_filters__({})

    _on_server(view, widen)

    page.wait_for_function(
        f"""() => {{
          const plot = ({LIVE})('VegaPlot')
          return plot.data_sources.data.get_length() === 4
        }}""",
        timeout=10000,
    )
    # Every row lies inside the lasso, so the chart draws all four alike.
    page.wait_for_function(
        f"""() => {{
          const symbols = ({SYMBOLS})()
          return JSON.stringify(symbols.map(s => s[0])) === '[1,2,3,4]'
            && new Set(symbols.map(s => s[1])).size === 1
        }}""",
        timeout=10000,
    )
