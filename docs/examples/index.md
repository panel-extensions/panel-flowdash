# Examples

## Two projects to try

Install FlowDash with Python 3.12 or newer and clone the examples once:

```bash
python -m pip install panel-flowdash
git clone --depth 1 https://github.com/panel-extensions/panel-flowdash.git
cd panel-flowdash
```

Run either command below and open `http://127.0.0.1:5006`. Both projects include
their data and work without a model. Stop the server with Ctrl+C before
starting another project.

<div class="grid cards" markdown>

-   [![Global emissions, a world map and a ranking by country](../assets/images/gallery/energy_transition.webp)](energy-transition.md)

    **[Energy Transition Tracker](energy-transition.md)**

    Open **Global Overview**. Change the year, compare CO₂ per person across countries and create a report from the dashboard.

    ```bash
    flowdash serve \
      examples/energy_transition \
      --address 127.0.0.1
    ```

-   [![Fleet capacity, a turbine map and a manufacturer ranking](../assets/images/gallery/wind_energy.webp)](wind-energy.md)

    **[Wind Energy Explorer](wind-energy.md)**

    Filter **Fleet Overview** by commissioning year. In **State Deep Dive**, pick a wind farm to see its turbines and capacity.

    ```bash
    flowdash serve \
      examples/wind_energy \
      --address 127.0.0.1
    ```

</div>

## More examples

<div class="grid cards" markdown>

-   [![Ship Traffic: 232 million AIS positions on a national map coloured by vessel type](../assets/images/gallery/ship_traffic.webp)](ship-traffic.md)

    **[Ship Traffic](ship-traffic.md)**

    Brush a month of US ship positions on a datashaded map, then follow Baltimore's cargo ships after the Key Bridge collapse.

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
