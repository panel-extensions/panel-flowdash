# Link Selections

Brush a chart to highlight matching rows on every linked chart, including
that chart. Tables, KPIs and text show only the matching rows.

For example, brush a region on a longitude-latitude scatter plot and select
10 to 20 knots on a speed histogram. Both charts highlight ships travelling at
10 to 20 knots in that region. The other ships stay visible but dimmed. A table
lists just the highlighted ships. Clear either brush to keep only the other
condition, or clear both to restore the full view. Global filters still apply.

## The pattern

Connect each view directly to its data. For example, connect three Vega-Lite
charts to the same table and give each chart an interval selection on its x
axis. FlowDash handles the highlighting:

```yaml
params:
  - name: brush
    select: {type: interval, encodings: [x]}
mark: point
encoding:
  x: {field: price, type: quantitative}
  y: {field: category, type: nominal}
```

FlowDash links views by default, including on saved dashboards. You don't
need edges between charts. A linked view that cannot apply a selection shows
*Not highlighted* on a chart or *Not filtered by* on a table, for example
when the data has no `price` column. Hover over the hint for the reason.

Vega-Lite, DeckGL and Grid views update marks in the browser. For simple
Vega-Lite counts and sums by category or bin, FlowDash queries the totals and
the selected amounts together and draws them as two layers. DuckDB tables
fetch a page at a time and KPIs compute the aggregate in the database.

A chart of individual rows still shows at most `row_limit` rows. An
aggregation that can't run at the source uses the rows in the browser if
they fit. If they're truncated, or the spec combines several views or
layers, the chart shows *Not highlighted* for brushes it can't highlight.
You can still filter it by other views' selections. If its data exceeds the
row limit, FlowDash applies those filters at the source before taking rows.

In the **Tile** tab, turn off **Linked selections** to stop a view from
both sending and receiving selections. In YAML, use the
[`selections` list](../reference/dashboard-yaml.md#selections) to exclude
views or define independent groups. The dashboard saves the groups, not
the current brushes.

## Brush a large point map

For more than 50,000 longitude and latitude pairs, use a single
`DatashaderLayer` instead of a `ScatterplotLayer`. This layer aggregates the
whole input after global filters, without applying the map's row limit.

Install `panel-flowdash[points]` on the server. Until datashader-js publishes
its deck.gl entry point, build the WASM bundle from
[datashader-rs #108](https://github.com/philippjfr/datashader-rs/pull/108)
with `pixi run -e js build-npm` in that checkout. Before starting FlowDash, set
`FLOWDASH_DATASHADER_BUNDLE` to the absolute path of
`js/datashader-js/dist/datashader-deckgl-wasm.min.mjs`. Only use a trusted build:
the browser runs this module.

For example, set the `Views/DeckGL` node's `config.spec` to:

```yaml
layers:
  - "@@type": DatashaderLayer
    getPosition: "@@=[lon, lat]"
    category: vessel_type
    key: mmsi
    selectionFields: [speed]
```

Use **Box** or **Lasso** to select a region. In **Pan** mode, click a ship to
select its whole track by `key`, or omit `key` to select a pixel. Click a legend
entry to select one category (up to 12 categories). **Clear** removes the
map's selection but leaves a speed brush on another chart in effect.

List other brush columns in `selectionFields` so they load with the map even
if the other charts haven't loaded yet. The server keeps those columns and
the spatial index, at most 4 GiB of them per map: 4 bytes a row for float32
coordinates, 32-bit numbers and categories, 8 for other numbers and dates.
To serve more, for example a month of ship positions, set
`FLOWDASH_DATASHADER_MAX_BYTES` to the number of bytes a map may hold. By default the browser aggregates up to 16 MiB of point
coordinates and category codes. Above that limit, or with `mode: server`,
only pixel aggregates travel to the browser. The map always dims the full
view behind the intersection, even when **Filter instead of highlight** is on.

Each session loads its own copy of a map's columns unless the component that
outputs the data declares it the same for everyone with
`panel_flowdash.share_data(frame, key)`. Maps over data declared with an equal
key from the same file, and with the same global filters, columns and layer
settings, then share one copy, which is released when the last of them closes.
Keys are kept apart by the file that declares them, so components or projects
served from one process can't share by accident; within a file, give each
dataset its own key. Together these shared copies stay within
`FLOWDASH_DATASHADER_MAX_BYTES`, and a map that would exceed it while others
are open is refused rather than evicting theirs. Put the data's
version in the key, such as its files' modification times, so new data loads
afresh, and don't declare data that differs between users unless the key
includes the user:

```python
version = tuple((p, p.stat().st_mtime_ns) for p in files)
config.positions = share_data(connection.read_parquet(files), ("positions", version))
```

## Map similar records

Which station years had similar weather? Connect the climate example's
annual records to **Embed and project** (`Data/EmbedAndProject`). Set
**Columns** to `hot_days`, `frost_days` and `warm_nights` and choose **PCA**.
Connect `projected` to a new **DeckGL Map**. With the [points extension and
bundle](#brush-a-large-point-map) installed, the map opens on a Cartesian
plane, even though the records also contain latitude and longitude.
To color the points by region, use this map spec:

```yaml
layers:
  - "@@type": DatashaderLayer
    coordinates: cartesian
    getPosition: "@@=[x, y]"
    category: region
    selectionFields: [year]
```

Connect a table, a KPI counting years and a chart of hot days by year to
`projected`. Lasso a group of points to see which years they represent. The
chart highlights those years, the table lists them and the KPI counts them.
Brush a year range on the chart to narrow the selection on the map.
**Treat the map as exploratory.** Distances and cluster sizes are not
meaningful measures of similarity or frequency.

Here the lasso selected 599 of the 3,885 station years. The KPI counts
those records and the map dims the other points.

![Climate station years after selecting the left side of the projection](../assets/images/climate-projection.png)

To link views of the original data, set **Row key** to a unique, non-null
column shared by those views. For annual records use a station-year ID,
not the station alone. Without a key, the transform adds `row_key` from
row positions before sampling. In that case, feed linked views from
`projected` so they have the same key. The output keeps the input fields
and adds `x` and `y`. If a new name is taken, the transform prefixes it
with `_` until it is free.

By default, the transform standardizes numeric columns and one-hot encodes
other fields, excluding the row key. Missing numeric values use the column
mean. When a field has more than 32 categories, the 31 most frequent get
individual indicators and the rest share one. To compare free text, install
`panel-flowdash[embeddings]` and select **Text columns**. This adds those
fields to the projection using model2vec instead of category indicators.
The first use downloads `minishlab/potion-base-8M`. Text stays local.

**Auto** uses UMAP with `panel-flowdash[umap]` installed, otherwise PCA.
Fewer than four rows always use PCA. For UMAP, `n_neighbors` controls how
many neighbors influence a point and `min_dist` controls how tightly points
can pack together. Set `seed` to repeat the sampling and UMAP layout.

Above `sample_size` (10,000 by default), the map reports the sample size.
For in-memory frames it samples across the input. For lazy or remote
queries it samples from at most the first twice that many rows to bound
the read. Filter or order those inputs upstream if the first rows are
unrepresentative. The node reuses the projection while the data and settings
stay the same. Brushing does not move the points.

## Show a small selection on its own scale

If a few selected ships barely show up on the histogram, open its **Tile**
tab and turn on **Filter instead of highlight** under **Linked selections**.
The histogram now counts only ships in the region you brushed on the map.
It still shows the whole speed distribution for that region when you brush
10 to 20 knots on the histogram itself. Clear the map brush to see all ships
again, with 10 to 20 knots still highlighted.

The dashboard saves this choice per chart as `filter_selections: true` in
its `config`. Leave it off to keep the other rows visible but dimmed.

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

Use `within` for a lasso. The first field gives the x coordinates and `y` names
the second column. Both columns and the vertices must use the same data units.

```python
from panel_flowdash import Polygon, Predicate, Selection

region = Polygon([(-2, 50), (1, 50), (0, 52)])
lasso = Selection((Predicate("lon", "within", (region,), y="lat"),), source="map")
```

A `Polygon` can also take a list of disjoint rings, with at most 2,048 edges
across all rings. A polygon excludes points on its edges, while
`Box(x0, y0, x1, y1)` and `Circle(x, y, radius)` include them.
DuckDB uses the spatial extension if already loaded, otherwise it tests edge
crossings in SQL. A custom Queryable must include `"within"` in the set
returned by `predicate_ops()` to receive these predicates. Otherwise the view
reports the skipped filter instead of fetching rows to test in Python.

If a chart lacks a coordinate, FlowDash can query a match flag for each
displayed row. The flags must arrive in the same order as the rows, so
FlowDash skips this query if DuckDB's `preserve_insertion_order` was off when
it loaded the chart. Refresh the chart if you change this setting.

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
`__flowdash_apply_selections__(selections)`. For a chart, highlight the
intersection of all the selections, including its own. For a table or KPI,
push the predicates into the same query as the global filters. Return
`{source: reason}` for selections the query could not apply.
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
following one chart. Restore the brush with the new selection parameter's
`value` or call `self._link.clear()` to discard it. The editor unlinks the
component when its node is removed.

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
  Without a step the brush keeps the exact range and can cut through a bin. Give
  selectable histograms a `step`.
- **Aggregated charts** select their grouping field: brushing a bar chart of
  the sum per category gives `category in [...]`, which a filter applies to the
  raw rows.
- **HoloViews**: `BoundsXY`, `BoundsX` and `BoundsY` give ranges on the
  element's dimensions; a box on a categorical axis is unsupported, since its
  bounds are positions rather than values. `Selection1D`, which Bokeh's box,
  lasso and tap tools fill, gives the selected values of a key column: by
  default the element's first key dimension when it is categorical and its
  values are unique, as for `Bars`, and row positions otherwise. Use
  `SelectionXY` for explicit categories or ranges and `Lasso` for a polygon
  on two numeric dimensions. `from_holoviews` uses the stream's source if you
  omit the element. For a `DynamicMap`, it uses the last element shown.
- **Lassos**: `link_stream` simplifies the path with a tolerance of 0.5% of
  the gesture's extent on each axis.
  For a one-pixel tolerance at the current zoom, pass
  `viewport=(x_range, y_range, width, height)` to `from_holoviews`, with
  width and height in pixels. A figure eight selects both lobes. FlowDash
  keeps only exterior rings, so it fills any holes in the drawn shape.
  It drops lobes smaller than one square pixel. A straight drag or a
  gesture with no remaining lobes clears the selection.
  For Bokeh or datashader-bokeh geometry dictionaries, use
  `from_geometry(event, "lon", "lat")`.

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
collect rather than each running its own queries. If a linked query takes
more than a second, the tile shows *Updating*. Only the latest result is
used.
