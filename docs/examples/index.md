# Examples

Each project in the repository's
[`examples/`](https://github.com/panel-extensions/panel-flowdash/tree/main/examples)
directory runs with `flowdash serve examples/<name>`. Their pages say what each
one shows, how to run it and where its source is.

<div class="grid cards" markdown>

-   [![Wind Energy Explorer: KPIs, a turbine map and a manufacturer ranking](../assets/images/gallery/wind_energy.webp)](wind-energy.md)

    **[Wind Energy Explorer](wind-energy.md)**

    A complete project with seeded dashboards that uses every FlowDash feature on real data.

-   [![Energy Transition Tracker: KPIs, a world map and a ranking of countries](../assets/images/gallery/energy_transition.webp)](energy-transition.md)

    **[Energy Transition Tracker](energy-transition.md)**

    CO₂ and energy data for 223 countries, with linked selections, a live report, a dashboard template and dashboards built by the assistant.

-   [![City Climate: station trends, annual temperatures and heat extremes](../assets/images/gallery/climate.webp)](climate.md)

    **[City Climate](climate.md)**

    Compare warming and hot days across 60 cities, then read a report with numbers from the same weather stations.

-   [![Complex Dataflow: a turbine map, a capacity chart and a table filtered by state](../assets/images/gallery/complex_dataflow.webp)](complex-dataflow.md)

    **[Complex Dataflow](complex-dataflow.md)**

    Five Viewer components where one filter fans out to a table, a Vega chart and a deck.gl map.

-   [![Simple Dataflow: a category selector wired to a display](../assets/images/gallery/simple_dataflow.webp)](simple-dataflow.md)

    **[Simple Dataflow](simple-dataflow.md)**

    Three function components and one edge: the smallest project with a dataflow.

-   [![Basic Pages: an About page with a counter](../assets/images/gallery/basic.webp)](basic.md)

    **[Basic Pages](basic.md)**

    Two pages and no components: a project that only adds pages to the app.

</div>

## Walkthroughs

These pages build their components on the page rather than serving a project
from `examples/`.

[Viewer Components](viewer-components.md)
:   Build components as Panel `Viewer` subclasses with automatic port introspection.

[Multi-step Pipeline](pipeline.md)
:   Wire three components into a data pipeline: source, transform, display.
