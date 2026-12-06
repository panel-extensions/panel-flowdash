# Build Dataflow Dashboards in Python

**panel-flowdash is a framework for building visual, dataflow-driven dashboards
with Panel.** Define components with typed ports, wire them together, and persist
layouts to SQLite, JSON files or a store of your own.

![The FlowDash wiring canvas with components connected by typed ports](assets/images/wiring-canvas.png)

!!! tip "Quick Demo"
    New to FlowDash? **[Try the quickstart &rarr;](quickstart.md)** or
    **[pick a learning path &rarr;](paths/index.md)**

## Why FlowDash?

- **Component-first architecture**: define reusable building blocks with `@register` or as Viewer subclasses.
- **Typed dataflow**: ports carry type information for compile-time and runtime validation.
- **Visual wiring**: connect components in a node editor, with cycle detection and single-source enforcement.
- **Edge transforms**: reshape a value along a connection, picking a column, filtering rows or aggregating, without writing a component.
- **Persistence**: dashboard layouts, edges, and grid positions are stored in SQLite, as JSON files, in memory, or in a store you implement.
- **One command to serve**: `flowdash serve my_project/` scans, registers, and launches.
- **Or no command at all**: embed the `FlowDash` editor in an app you are already building.

## Quickstart

```python
from panel_flowdash import register

@register(component=True, page=False, provides=[{"key": "ticker", "type": "str"}])
def app(config):
    import panel_material_ui as pmui

    select = pmui.Select(label="Ticker", options=["AAPL", "GOOG", "MSFT"])
    config.ticker = select.param.value  # publish the selection on the `ticker` output
    return select
```

```bash
flowdash serve my_project/ --port 5006
```

## Where to start

Pick the path for what you do. Each takes about ten minutes, on the same
example project, and links to the guides below for the details.

- [Analyst](paths/analyst.md): read dashboards and reports, filter them and ask questions about the data
- [Builder](paths/builder.md): make dashboards and reports in the browser
- [Admin](paths/admin.md): serve a project for others, with sign-in, models, spend limits, permissions and the audit log
- [Developer](paths/developer.md): write components, configure the app, hook into the host and plug in your own store

The [Concepts](concepts/index.md) pages explain what FlowDash stores, how
values move through the node graph, what the agent may do and who may do what.
If you are evaluating FlowDash for your organisation, the [Trust](trust/index.md)
pages cover data handling, the security model, the audit log, sizing and the
upgrade policy.

## How-to guides

Build dashboards:

- [Wire the Dataflow](how-to/wire-dataflow.md) - connecting components with validation
- [Transform Edges](how-to/transform-edges.md) - reshaping values along a connection, and adding your own steps
- [Filter Dashboards](how-to/filter-dashboards.md) - global filters and filter nodes
- [Link Selections](how-to/link-selections.md) - a selection on one chart driving the others
- [Layout & Sizing](how-to/layout-and-sizing.md) - dashboard mode, sidebar components, and responsive tiles
- [Dashboard Settings and Refresh](how-to/dashboard-settings.md) - dashboard-wide settings and the shared refresh signal
- [Model Nodes](how-to/model-nodes.md) - summaries, decisions and gates
- [Tool Nodes](how-to/tool-nodes.md) - calling MCP and registered Python tools, with approval per run

Run a project:

- [Serve a Project](how-to/serve-project.md) - the `flowdash serve` CLI, the Ask home page and the admin view
- [Enable the AI Agent](how-to/enable-the-agent.md) - models, the assistant, Explore and the audit log
- [Manage Permissions](how-to/manage-permissions.md) - authentication, sharing and who may administer a dashboard
- [Deploy for Many Users](how-to/deploy-for-many-users.md) - processes per user, sticky-session proxies, shared state and load testing

Extend FlowDash:

- [Register Components](how-to/register-components.md) - the `@register` decorator and Viewer classes
- [Define Ports](how-to/define-ports.md) - typed inputs and outputs for dataflow wiring
- [Configure Nodes](how-to/configure-nodes.md) - design-time configuration and custom editors
- [Node Actions and Provenance](how-to/node-actions.md) - node menu entries and provenance labels
- [Add a Project File Section](how-to/project-sections.md) - your own section of `flowdash.yaml`
- [Persist Dashboards](how-to/persist-dashboards.md) - SQLite, JSON folder and in-memory stores for layouts and edges
- [Embed the Editor](how-to/embed-the-editor.md) - using `FlowDash` programmatically, without the routing

## Examples

- [Examples gallery](examples/index.md)

## Reference

- [API reference](reference/panel_flowdash.md)
- [Release notes](releases.md)
