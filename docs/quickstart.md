# Quickstart

Connect a company selector to a heading. When you select a different company,
the heading updates without a page reload. You need Python 3.12 or newer.

## Install

```bash
python -m pip install panel-flowdash
```

This installs Panel too. You can follow the whole quickstart without a model
or an API key.

## Create a project

FlowDash expects a directory with section folders containing Python modules.
Create the following folders and files. Leave `__init__.py` empty. The other
two modules each export a function named `app` decorated with `@register`:

```
my_project/
    Analytics/
        __init__.py
        selector.py
        chart.py
```

## Define components

```python title="Analytics/selector.py"
from panel_flowdash import register

@register(
    page=False,
    component=True,
    provides=[{"key": "company", "type": "str"}],
    title="Company Selector",
)
def app(config):
    import panel as pn

    select = pn.ui.Select(label="Company", options=["ACME", "Globex", "Initech"])
    config.company = select.param.value
    return select
```

```python title="Analytics/chart.py"
from panel_flowdash import register

@register(
    page=False,
    component=True,
    requires=[{"key": "company", "type": "str"}],
    title="Company Chart",
)
def app(config):
    import panel as pn

    def title(company):
        return f"## Revenue for {company}"

    return pn.pane.Markdown(pn.bind(title, config.param.company))
```

The `provides` list declares output ports and `requires` declares input ports.
Each placed component gets its own `config` object, a `param.Parameterized`
with one parameter per port. A component publishes an output by assigning to
it: assigning the widget's `value` parameter, rather than its current value,
keeps the output following the selection. An input is read the same way, here
through `config.param.company` so the Markdown updates whenever a new value
arrives. When the two are wired together, picking a company in the selector
updates the heading in the Company Chart tile.

Until the chart's `company` input receives a value its tile shows a "This tile
needs company" placeholder, because inputs are required by default. See
[Define Ports](how-to/define-ports.md) for optional inputs and fallbacks.

## Serve

```bash
flowdash serve my_project/ --address 127.0.0.1
```

Run that command from the directory containing `my_project`. Leave the server
running and open `http://localhost:5006`.

1. On Home, choose **New**, then **Dashboard**. Enter a name and click **Create dashboard**.
2. Choose **Dataflow**. In the component palette, click **Company Selector** and **Company Chart** to add them to the canvas.
3. Zoom out with **−** if needed so you can see both nodes. Drag from the `company` output on the right of **Company Selector** to the `company` input on the left of **Company Chart**.
4. Choose **Layout**. Change **Company** from **ACME** to **Globex** and look for **Revenue for Globex**.
5. Click **Save**, then **Done**. Reopen the dashboard from **Home** to see the saved connection.

## Wire it in Python

The same dashboard can be built without the browser, which is also how you
would test it. Run this from the directory containing `my_project`. It uses
an in-memory store, so it leaves the dashboard you just saved alone:

```python
from panel_flowdash import FlowDash, MemoryAssetStore

editor = FlowDash("my_project", store=MemoryAssetStore())
selector = editor.add_component("Analytics/selector")
chart = editor.add_component("Analytics/chart")
assert editor.connect(selector, "company", chart, "company") is True

assert editor.graph.get_state(chart).company == "ACME"
```

See [Embed the Editor](how-to/embed-the-editor.md) for everything the editor
can do from code.

## What happens under the hood

1. `build_registry()` imports each module and extracts `@register` metadata.
2. `build_component_specs()` creates typed port definitions for each component.
3. `DataflowGraph` manages wiring between component node states.
4. On the server, **Save** writes the layout and connections to `my_project/assets.db`.

## Next steps

- [Register Components](how-to/register-components.md) for the full decorator API
- [Define Ports](how-to/define-ports.md) for typed ports and Viewer introspection
- [Wire the Dataflow](how-to/wire-dataflow.md) for validation rules and runtime error handling
- [Learning paths](paths/index.md) for a guided tour by role: analyst, builder, admin or developer
