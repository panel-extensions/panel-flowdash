# FlowDash

[![CI](https://img.shields.io/github/actions/workflow/status/panel-extensions/panel-flowdash/ci.yml?style=flat-square&branch=main)](https://github.com/panel-extensions/panel-flowdash/actions/workflows/ci.yml)
[![pypi-version](https://img.shields.io/pypi/v/panel-flowdash.svg?logo=pypi&logoColor=white&style=flat-square)](https://pypi.org/project/panel-flowdash)
[![docs](https://img.shields.io/badge/docs-panel--extensions.github.io-1B7F5B?style=flat-square)](https://panel-extensions.github.io/panel-flowdash/)
[![license](https://img.shields.io/badge/license-BSD--3-blue?style=flat-square)](https://github.com/panel-extensions/panel-flowdash/blob/main/LICENSE.txt)

**Describe the dashboard or report you need and the assistant builds it, with every number, chart and sentence traceable to its source.**

FlowDash (`panel-flowdash`) is a [Panel](https://panel.holoviz.org) framework
and app for multi-page dashboards and written reports. The assistant builds and
edits them from a request, with the model you choose, and what it makes stays
open to inspection: the node graph, each node's spec, the requests and tool
calls behind each change, and YAML you can review and keep in git. Components
are plain Python, so you decide what the assistant builds with.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/hero-dark.webp">
  <img alt="The Global Overview dashboard of the Energy Transition Tracker example: Year and Metric controls in the bar above KPIs, a world map and a ranking" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/hero-light.webp">
</picture>

## Why FlowDash

- **The assistant builds it.** Ask for a dashboard, a chart or a change and the assistant places the components, wires and configures them and lays out the tiles. In a report, Ask AI writes or rewrites a passage in place.
- **Every number traces back.** The node graph shows where each value comes from and the code panel shows each node's spec. "How was this made?" on a tile shows the request that made it, and in the session that ran it, every model and tool call. Nodes can label their provenance, such as "Metric: capacity", and a warning like a row cap follows every number computed from it.
- **Reviewable in git.** A dashboard downloads as readable YAML, including the requests that changed it, so a change is a diff you can review and keep.
- **Reports from the same graph.** Create a report from a dashboard and its prose is filled from the same outputs, exported to HTML or Word.
- **You stay in control.** Components are plain Python functions or Panel `Viewer` classes with `@register`, with typed ports checked as they are wired. Sign-in, groups and permissions, sharing, scheduled reports, model spend limits and an audit log are set up from the admin view.

## Install

```bash
pip install panel-flowdash
```

FlowDash needs Python 3.12 or newer. Add the `agent` extra (`pip install "panel-flowdash[agent]"`) for Ask and the assistant.

## Quickstart

Serve the example in the screenshot; it ships its data and runs offline:

```bash
git clone https://github.com/panel-extensions/panel-flowdash
flowdash serve panel-flowdash/examples/energy_transition
```

Or write a component of your own. Save this as `Analytics/selector.py` in a new project directory `my_project/`:

```python
# Analytics/selector.py
from panel_flowdash import register

@register(component=True, page=False, provides=[{"key": "company", "type": "str"}])
def app(config):
    import panel_material_ui as pmui

    select = pmui.Select(label="Company", options=["ACME", "Globex"])
    config.company = select.param.value  # publish the selection on the `company` port
    return select
```

Then run `flowdash serve my_project/` and place it on a dashboard. The
[quickstart](https://panel-extensions.github.io/panel-flowdash/quickstart/)
wires it to a second component.

## A closer look

<table>
  <tr>
    <td width="50%"><img alt="The assistant beside the dashboard in edit mode, with the line chart of world CO₂ emissions it just added highlighted" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/assistant-light.webp"><br><b>Build</b> a dashboard by describing it; the assistant adds, wires and lays out the tiles.</td>
    <td width="50%"><img alt="How was this made? beside the dashboard: the request behind the new chart, its source, cost and every model and tool call" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/trace-light.webp"><br><b>Trace</b> a chart back to the request, the source and each tool call behind it.</td>
  </tr>
  <tr>
    <td width="50%"><img alt="The dataflow canvas in edit mode with the World Map node selected and its settings in the inspector" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/build-light.webp"><br><b>Inspect</b> the node graph and each node's settings and spec.</td>
    <td width="50%"><img alt="A report created from the dashboard, with live numbers filled into the prose" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/report-light.webp"><br><b>Report</b> on the same outputs, with numbers that follow the controls.</td>
  </tr>
  <tr>
    <td width="50%"><img alt="Ask beside the dashboard, answering a question with a five-row table" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/ask-light.webp"><br><b>Ask</b> about the data and add the answer to the dashboard.</td>
    <td width="50%"><img alt="The admin view's General settings: administrators, assets and Explore defaults" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/353b43da77af47a04d7607e0a63b6417e8a9375b/docs/assets/images/landing/admin-light.webp"><br><b>Administer</b> sign-in, models, permissions and the audit log.</td>
  </tr>
</table>

## Learn more

- [Documentation](https://panel-extensions.github.io/panel-flowdash/), with learning paths for analysts, builders, admins and developers
- [Examples gallery](https://panel-extensions.github.io/panel-flowdash/examples/)
- [Register components](https://panel-extensions.github.io/panel-flowdash/how-to/register-components/), including `Viewer` classes, and [embed the editor](https://panel-extensions.github.io/panel-flowdash/how-to/embed-the-editor/) in your own Panel app
- [Serve a project](https://panel-extensions.github.io/panel-flowdash/how-to/serve-project/) and the [command line reference](https://panel-extensions.github.io/panel-flowdash/reference/generated/cli/)

[Lumen 2.0](https://github.com/holoviz/lumen/tree/branch_2.0), in development, is the data and AI layer built on FlowDash: sources such as DuckDB, Snowflake and BigQuery, SQL pipelines and analyses, and `lumen serve --flowdash` to open Explore over your own data.

## Contributing

Contributions are welcome. Clone the repository and run the tests with
[pixi](https://pixi.sh):

```bash
git clone https://github.com/panel-extensions/panel-flowdash
cd panel-flowdash
pixi run test
```

[CONTRIBUTING.md](https://github.com/panel-extensions/panel-flowdash/blob/main/CONTRIBUTING.md) covers the compiled component bundles, the
docs screenshots and how to write release notes. FlowDash is BSD-3 licensed
and part of the [HoloViz](https://holoviz.org) ecosystem.
