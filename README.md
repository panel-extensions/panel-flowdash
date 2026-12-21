# FlowDash

FlowDash is a [Panel](https://panel.holoviz.org/) app for building dashboards and reports in the browser. Arrange charts and controls yourself or ask the assistant to put them together. You can follow a number back through the graph to its source, change how it's calculated and use the result in a report. Save the dashboard as YAML to review changes in Git, or write your own components in Python.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://panel-extensions.github.io/panel-flowdash/assets/images/landing/hero-dark.webp">
  <img alt="Energy Transition Tracker showing global emissions, a world map and countries ranked by emissions per person for the selected year" src="https://panel-extensions.github.io/panel-flowdash/assets/images/landing/hero-light.webp">
</picture>

## Install

Use Python 3.12 or newer:

```bash
python -m pip install panel-flowdash
```

The dashboards below work without a model. For [Ask](https://panel-extensions.github.io/panel-flowdash/how-to/enable-the-agent/), install `panel-flowdash[agent]` and your model provider's client. Other extras cover MCP tools (`mcp`), encrypted keys (`secrets`), report downloads (`export`, `pdf`) and storage (`sql`, `object`, `s3`, `gcs`, `azure`).

## Run the dashboard above

```bash
git clone --depth 1 https://github.com/panel-extensions/panel-flowdash.git
cd panel-flowdash
flowdash serve examples/energy_transition --address 127.0.0.1
```

Open `http://127.0.0.1:5006`, choose **Global Overview** and change **Year**. The map and ranking update together. Choose **Edit**, then **Dataflow** to see how they're connected.

## Examples

Run one project at a time with `flowdash serve examples/<directory>` from the repository root.

- [Energy Transition Tracker](https://panel-extensions.github.io/panel-flowdash/examples/energy-transition/) (`energy_transition`): compare countries' emissions and electricity mix, then generate a report.
- [Wind Energy Explorer](https://panel-extensions.github.io/panel-flowdash/examples/wind-energy/) (`wind_energy`): explore US wind farms by commissioning year, state and project.
- [Complex Dataflow](https://panel-extensions.github.io/panel-flowdash/examples/complex-dataflow/) (`complex_dataflow`): drive a map, chart and table from one filter. Install `pyarrow` first.
- [Simple Dataflow](https://panel-extensions.github.io/panel-flowdash/examples/simple-dataflow/) (`simple_dataflow`): connect a category selector to a display.
- [Basic Pages](https://panel-extensions.github.io/panel-flowdash/examples/basic/) (`basic`): serve two Python pages without a dashboard.

## Write a component

Save this as `my_project/Analytics/selector.py`:

```python
# Analytics/selector.py
from panel_flowdash import register


@register(component=True, page=False, provides=[{"key": "company", "type": "str"}])
def app(config):
    import panel as pn

    select = pn.ui.Select(label="Company", options=["ACME", "Globex"])
    config.company = select.param.value
    return select
```

Run `flowdash serve my_project --address 127.0.0.1`. The [quickstart](https://panel-extensions.github.io/panel-flowdash/quickstart/) connects the selection to a second component.

[Documentation](https://panel-extensions.github.io/panel-flowdash/) · [Learning paths](https://panel-extensions.github.io/panel-flowdash/paths/) · [Command line](https://panel-extensions.github.io/panel-flowdash/reference/generated/cli/) · [Contributing](https://github.com/panel-extensions/panel-flowdash/blob/main/CONTRIBUTING.md) · [BSD license](https://github.com/panel-extensions/panel-flowdash/blob/main/LICENSE.txt)
