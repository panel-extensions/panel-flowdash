# Link Selections

Brush a chart to filter the other charts, tables and KPIs on the dashboard.
The chart you brush keeps its rows so you can change the selection. Clearing
the brush removes its filter. Other selections and global filters still apply.

If you brush a second chart, the first chart redraws with fewer rows. Its
**Selected** chip shows the original selection, even if some of those rows
are now out of view. Click the chip to clear that selection or brush the
chart again to replace it.

## The pattern

Connect each view directly to its data. For example, connect three Vega-Lite
charts to the same table and give each chart an interval selection on its x
axis. Use the selection to dim the marks outside the brush:

```yaml
params:
  - name: brush
    select: {type: interval, encodings: [x]}
mark: point
encoding:
  x: {field: price, type: quantitative}
  y: {field: category, type: nominal}
  opacity: {condition: {param: brush, value: 1}, value: 0.2}
```

FlowDash links views by default, including on saved dashboards. You don't
need edges between charts. A linked view that cannot apply a selection shows
*Not filtered by* with the source and a reason, for example if its data
has no `price` column.

In the **Tile** tab, turn off **Linked selections** to stop a view from
both sending and receiving selections. In YAML, use the
[`selections` list](../reference/dashboard-yaml.md#selections) to exclude
views or define independent groups. The dashboard saves the groups, not
the current brushes.

## The value

A `Selection` holds predicates on fields of the chart's data and the id of
the node it was made on:

```python
from panel_flowdash import Predicate, Selection

Selection(
    (Predicate("category", "in", ("A", "B")), Predicate("price", "range", (10, 20))),
    source="chart",
)
```

A `range` predicate keeps rows within `(start, end)`, both included, or only
the start with `closed="left"`. An `in` predicate keeps rows equal to one of
its values. A selection without predicates is empty and keeps every row.
`Selection.filter(df)` applies it to a DataFrame.

A selection that names rows by their position in the chart, such as a
Vega-Lite point selection without `fields`, has `index` set instead of
predicates. It cannot be applied to other data, so filters refuse it: select
on fields instead.

## Filter a DataFrame by a selection

Use **Filter by selection** (`Data/FilterBySelection`) for a transform or
Python function that needs selected rows, not to link views. It takes a
DataFrame on `data` and a selection on `selection`, and outputs the matching
rows on `filtered`. Until a selection arrives, and whenever it is empty, every
row passes. Its tile says how many rows the selection keeps, such as
`412 of 1,000 rows: category in [A, B]`. In code, with
[`DashboardOps`](enable-the-agent.md#use-the-tools-in-your-own-agent):

```python
ops.add_node("Data/FilterBySelection", {}, name="brushed")
ops.connect("sales.data", "chart.data")
ops.connect("sales.data", "brushed.data")
ops.connect("chart.selection", "brushed.selection")
ops.connect("brushed.filtered", "calculate_revenue.data")
```

A view that implements the [global filter protocol](filter-dashboards.md)
opts into linked selections by implementing
`__flowdash_apply_selections__(selections)`. Push the
predicates from all the selections into the same query as the global
filters. Return `{source: reason}` for selections the query could not apply.
An empty sequence clears the linked selections.

## Give a component a selection output

`link_selection` follows a `pn.pane.Vega` or a HoloViews stream and writes
the selection to a parameter of the component, stamped with its node id:

```python
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import SELECTION_TYPE, Selection, link_selection, register
from panel_flowdash.selection import EMPTY


@register(
    component=True,
    page=False,
    tags=["view"],
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
    provides=[{"key": "selection", "type": SELECTION_TYPE}],
)
class BrushChart(Viewer):
    data = param.DataFrame()

    selection = param.ClassSelector(class_=Selection, default=EMPTY)

    def __init__(self, **params):
        super().__init__(**params)
        self._pane = pn.pane.Vega(self._spec())
        self._link = link_selection(self, self._pane)

    def _spec(self):
        return {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
            "mark": "bar",
            "data": {"values": self.data},
            "encoding": {
                "x": {"field": "category", "type": "nominal"},
                "y": {"aggregate": "sum", "field": "price", "type": "quantitative"},
                "opacity": {"condition": {"param": "brush", "value": 1}, "value": 0.2},
            },
        }

    @param.depends("data", watch=True)
    def _update(self):
        self._pane.object = self._spec()

    def __panel__(self):
        return self._pane
```

Giving the pane a new chart, as `_update` does when the data changes, clears
the selection. A component that builds a new pane instead passes the link
back, `link_selection(self, new_pane, link=self._link)`, so the output keeps
following one chart. The editor unlinks the component's links when its node
is removed.

For HoloViews, pass the stream and the element it selects on:
`link_selection(self, hv.streams.BoundsXY(source=points), element=points)`.

## How selections are read

- **Vega-Lite interval**: a range per encoded field on a continuous scale, and
  the covered values on a discrete one. Temporal values become naive datetimes
  in UTC, as Panel sends naive datetimes.
- **Vega-Lite point**: the selected values of its `fields`. A point selection
  without fields names rows by position, which filters refuse. Point
  selections on temporal fields do not reach Python: Panel cannot read them.
- **Time units**: a brush on a field with a time unit that starts with the year,
  such as `yearmonth` or `yearweek`, keeps the whole units Vega highlights,
  those whose start the brush covers, as a range closed on the left. Vega
  reports the field as `yearmonth_date`; the selection names `date`. Local
  units are cut in the browser's timezone and `utc` units in UTC, as Vega cuts
  them. A repeating unit such as `month`, `monthdate` or `hours` puts the same
  month or hour of every year together, which a range of dates cannot express,
  so such a brush is unsupported.
- **Binned fields**: on a chart that aggregates, such as a histogram, a fixed
  `bin.step` lets the brush keep the whole bins whose midpoint it covers.
  Without a step Vega derives the bins from the data in the browser, so the
  brushed range is kept as it is and partly covered bins are cut. Give
  selectable histograms a `step`.
- **Aggregated charts** select their grouping field: brushing a bar chart of
  the sum per category gives `category in [...]`, which a filter applies to the
  raw rows.
- **HoloViews**: `BoundsXY`, `BoundsX` and `BoundsY` give ranges on the
  element's dimensions; a box on a categorical axis is unsupported, since its
  bounds are positions rather than values. `Selection1D`, which Bokeh's box,
  lasso and tap tools fill, gives the selected values of a key column: by
  default the element's first key dimension when it is categorical and its
  values are unique, as for `Bars`, and row positions otherwise. A `Lasso`
  stream's polygon cannot filter data and is unsupported; use Bokeh's lasso
  tool with `Selection1D` and a key column instead. For a `DynamicMap`, the
  element it shows last is used.

A selection that cannot filter data says why in `Selection.unsupported`, and
filters refuse it with that message.

## Dragging

A Vega pane sends a selection once the drag pauses for the link's
`debounce`, 150 milliseconds by default, rather than on every mouse move; a
`debounce` set on the pane itself is kept. Equal selections in a row are
reported once. Selections that arrive while one is being reported, for
example while the filters it drives run their queries, replace each other,
and only the newest is reported next. After a slow report the link waits half
as long, up to 200 milliseconds, before the next one, so a drag's selections
collect rather than each running its own queries.
