# Complex Dataflow

Five Panel `Viewer` components around the US wind turbine dataset: a source,
a state filter, and three views of the filtered rows, a Tabulator table, a
Vega-Lite bar chart of capacity per year and a deck.gl map. It lives in
[`examples/complex_dataflow`](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/complex_dataflow).

```bash
pip install pyarrow
flowdash serve examples/complex_dataflow
```

The source reads the dataset from `datasets.holoviz.org` on first use, so the
example needs a network connection and a Parquet reader.

![A dashboard with the source and State Filter as controls, a turbine map, a capacity chart and a table](../assets/images/gallery/complex_dataflow.webp)

The project ships no dashboards. Choose **Dashboards** in the rail, then **New dashboard**. Name it, click **Create dashboard**, select **Dataflow** and add the
five components and wire them:

```
Wind Turbines Source --dataset--> State Filter --filtered--> Data Table
                                               --filtered--> Capacity by Year
                                               --filtered--> Location Map
```

The source and the filter are sidebar components, so they sit with the
dashboard's controls. Picking a state updates all three views.

## What it shows

| Feature | Where in the example | How-to |
| --- | --- | --- |
| Viewer components | every module in `Components/` is a `pn.viewable.Viewer` | [Using Viewer subclasses](../how-to/register-components.md#using-viewer-subclasses) |
| Outputs from `@param.output` | `dataset` on the source, `filtered` on *State Filter* | [Define ports](../how-to/define-ports.md#outputs-from-paramoutput) |
| Inputs from Parameters | `dataset` on *State Filter*, `filtered` on each view | [Define ports](../how-to/define-ports.md#inputs-from-param-declarations) |
| Fan-out | one `filtered` output feeds three views | [Wire the dataflow](../how-to/wire-dataflow.md#fan-in-and-diamonds) |
| Sidebar components | `sidebar=True` on the source and *State Filter* | [Layout & sizing](../how-to/layout-and-sizing.md#sidebar-components) |
| Panel extensions | `pn.extension("tabulator", "vega", "deckgl", ...)` in `__init__.py` | [Project initialization file](../how-to/serve-project.md#project-initialization-file) |
| A contextbar | `configure_layout` puts a chat panel in the contextbar | [Page-aware sidebar and contextbar](../how-to/serve-project.md#page-aware-sidebar-and-contextbar) |
| Palette grouping | a Material `icon` on every component, `tags=["source"]` on the source | [The component palette](../how-to/register-components.md#the-component-palette) |
