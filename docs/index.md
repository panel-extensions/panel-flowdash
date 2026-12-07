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

The [how-to guides](how-to/index.md) hold the steps for one task each,
grouped like the paths: using dashboards, building them, running a project
and extending FlowDash in Python.

## Examples

- [Examples gallery](examples/index.md)

## Reference

- [API reference](reference/panel_flowdash.md)
- [Release notes](releases.md)
