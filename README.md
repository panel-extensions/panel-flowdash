# FlowDash

[![CI](https://img.shields.io/github/actions/workflow/status/panel-extensions/panel-flowdash/ci.yml?style=flat-square&branch=main)](https://github.com/panel-extensions/panel-flowdash/actions/workflows/ci.yml)
[![pypi-version](https://img.shields.io/pypi/v/panel-flowdash.svg?logo=pypi&logoColor=white&style=flat-square)](https://pypi.org/project/panel-flowdash)
[![conda-forge](https://img.shields.io/conda/vn/conda-forge/panel-flowdash?logoColor=white&logo=conda-forge&style=flat-square)](https://prefix.dev/channels/conda-forge/packages/panel-flowdash)
[![docs](https://img.shields.io/badge/docs-panel--extensions.github.io-1B7F5B?style=flat-square)](https://panel-extensions.github.io/panel-flowdash/)
[![license](https://img.shields.io/badge/license-BSD--3-blue?style=flat-square)](LICENSE.txt)

**Dashboards, reports and a chat over your data, built from plain Python components.**

FlowDash (`panel-flowdash`) is a [Panel](https://panel.holoviz.org) framework and app.
You write components as Python functions or classes with typed ports, wire and
arrange them in the browser, ask questions about the data, and serve the project
to your team.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/7e261743286d4b88bf8d530a576f896135ae1007/docs/assets/images/landing/hero-dark.webp">
  <img alt="The Global Overview dashboard of the Energy Transition Tracker example: KPIs, a world map and a ranking, with Year and Metric controls in the sidebar" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/7e261743286d4b88bf8d530a576f896135ae1007/docs/assets/images/landing/hero-light.webp">
</picture>

## Why FlowDash

- **Build in the browser.** Place components, wire their ports on a canvas and arrange the tiles. Every dashboard also reads as a report you can export to HTML or Word.
- **Components are plain Python.** A function or a Panel `Viewer` with `@register`. Ports are typed and checked as you wire them.
- **Ask your data.** Ask a question about a dashboard and get a table or chart you can add to it. The assistant builds and edits dashboards from a request, with the model of your choice.
- **Serve it for a team.** Sign-in, groups and permissions, sharing, comments, scheduled reports, model spend limits and an audit log, all set up from the admin view.
- **Open and inspectable.** A dashboard downloads as readable YAML you can review, keep in git and load again. The code panel shows each node's spec, and each change the agent makes is kept with the request behind it.

## Install

```bash
pip install panel-flowdash            # or: conda install -c conda-forge panel-flowdash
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
    <td width="50%"><img alt="The dataflow canvas in edit mode with the World Map node selected and its settings in the inspector" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/7e261743286d4b88bf8d530a576f896135ae1007/docs/assets/images/landing/build-light.webp"><br><b>Wire</b> components on the canvas and set them up in the inspector.</td>
    <td width="50%"><img alt="Ask beside the dashboard, answering a question with a table and an Add to this dashboard button" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/7e261743286d4b88bf8d530a576f896135ae1007/docs/assets/images/landing/ask-light.webp"><br><b>Ask</b> about the data and add the answer to the dashboard.</td>
  </tr>
  <tr>
    <td width="50%"><img alt="The dashboard's report view, with live numbers filled into the prose" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/7e261743286d4b88bf8d530a576f896135ae1007/docs/assets/images/landing/report-light.webp"><br><b>Report</b> on the same outputs, with numbers that follow the controls.</td>
    <td width="50%"><img alt="The admin view's General settings: administrators, assets and Explore defaults" src="https://raw.githubusercontent.com/panel-extensions/panel-flowdash/7e261743286d4b88bf8d530a576f896135ae1007/docs/assets/images/landing/admin-light.webp"><br><b>Administer</b> sign-in, models, permissions and the audit log.</td>
  </tr>
</table>

## Learn more

- [Documentation](https://panel-extensions.github.io/panel-flowdash/), with learning paths for analysts, builders, admins and developers
- [Examples gallery](https://panel-extensions.github.io/panel-flowdash/examples/)
- [Register components](https://panel-extensions.github.io/panel-flowdash/how-to/register-components/), including `Viewer` classes, and [embed the editor](https://panel-extensions.github.io/panel-flowdash/how-to/embed-the-editor/) in your own Panel app
- [Serve a project](https://panel-extensions.github.io/panel-flowdash/how-to/serve-project/) and the [command line reference](https://panel-extensions.github.io/panel-flowdash/reference/generated/cli/)

[Lumen](https://github.com/holoviz/lumen) is the data and AI layer built on FlowDash: sources such as DuckDB, Snowflake and BigQuery, SQL pipelines and analyses, and `lumen serve --flowdash` to open Explore over your own data.

## Contributing

Contributions are welcome. Clone the repository and run the tests with
[pixi](https://pixi.sh):

```bash
git clone https://github.com/panel-extensions/panel-flowdash
cd panel-flowdash
pixi run test
```

[CONTRIBUTING.md](CONTRIBUTING.md) covers the compiled component bundles, the
docs screenshots and how to write release notes. FlowDash is BSD-3 licensed
and part of the [HoloViz](https://holoviz.org) ecosystem.
