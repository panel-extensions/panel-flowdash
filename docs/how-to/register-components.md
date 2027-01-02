# Register Components

Every component or page in a FlowDash project is a Python module that exports
an `app` object annotated with `@register`. The decorator attaches metadata
without altering runtime behavior.

---

## The `@register` decorator

```python
from panel_flowdash import register

@register(
    page=False,
    component=True,
    title="Stock Filter",
    icon="filter_alt",
    description="Filters stock data by ticker symbol.",
    tags=["finance", "filter"],
    provides=[{"key": "filtered", "type": "DataFrame"}],
    requires=[{"key": "ticker", "type": "str"}],
)
def app(config):
    ...
```

`page=True` (the default) serves the module as a routable page and
`component=True` offers it in the editor's palette as a node. Every argument,
with its type and default, is listed in the [`register` reference](../reference/generated/register.md).
The guides for the arguments you are most likely to set:

- `provides`, `requires` and `placeholder`: [Define Ports](define-ports.md)
- `config_schema`, `config`, `config_editor`, `check_config`, `config_choices`
  and `config_completions`: [Configure Nodes](configure-nodes.md)
- `default_size`, `min_size`, `max_size`, `framed` and `sidebar`:
  [Layout & sizing](layout-and-sizing.md)
- `tags`, `icon`, `description` and `palette_presets`:
  [The component palette](#the-component-palette)
- `summary`: [Enable the agent](enable-the-agent.md)
- `handles_failures`: [Carry failures downstream](wire-dataflow.md#carry-failures-downstream)
- `allow_users`, `allow_groups`, `deny_users`, `deny_groups` and `authorize`:
  [Restricting pages](manage-permissions.md#restricting-pages)
- `aliases` and `port_aliases`: [Renaming components and ports](#renaming-components-and-ports)

### Registering classes built by a factory

`register(...)` returns its decorator before applying it, and the decorator's
`record` holds the metadata it will attach, so a function that builds
component classes from declarations can read the registered title (or any
other field) while it builds the class, and refuse a bad declaration in terms
the author recognizes:

```python
import param
from panel.viewable import Viewer

from panel_flowdash import register


def chart_component(spec):
    registration = register(page=False, component=True, title=spec["title"])
    title = registration.record.title
    if not spec.get("columns"):
        raise ValueError(f"{title}: declares no columns to plot.")
    namespace = {column: param.String() for column in spec["columns"]}
    namespace["__panel__"] = lambda self: ...
    return registration(type(spec["name"], (Viewer,), namespace))
```

The refusals `register` raises itself use the title too when one is given: an
invalid argument reads `Revenue by region: framed must be ...`, and a
`param.Parameterized` class that is not a `Viewer` is named by its title
rather than by a generated class name.

The project's source scan only finds modules whose classes or functions carry
an `@register(...)` decorator, so a module in a project section folder that
registers its classes through a factory is skipped without a warning. Export
factory-built classes from a [component library](#components-from-an-installed-library)
instead, for example a mapping named as `"my_library:COMPONENTS"`.

---

## The component palette

The editor lists components in a palette next to the canvas, grouped by the
role their ports suggest:

| Group | Components |
|-------|------------|
| Data sources | Outputs but no inputs |
| Transforms | Inputs and outputs |
| Views | No outputs, including the built-in Markdown, Notes, Heading, Divider, KPI and Image |
| Widgets | The built-in controls listed below |

A `source`, `transform`, `view` or `widget` tag overrides this, for example
for a data source whose inputs only tune the query:

```python
import panel as pn
import param

from panel_flowdash import register


@register(component=True, title="Wind Turbines Source", icon="storage", tags=["source"])
class WindTurbines(pn.viewable.Viewer):
    n_rows = param.Integer(default=1000)

    @param.output(param.DataFrame)
    def dataset(self):
        ...
```

Each entry shows the icon, title and a summary of its ports, such as
`in: dataset, state, out: filtered (DataFrame)`, and is marked *Placed* once it
is on the canvas. The search field above the list (press `/` to focus it)
matches the title, description, tags and port names and types.

Project components are imported lazily. Until a module has been imported the
palette uses the `provides` and `requires` declared on `@register`, and a
Viewer without them is listed under *Components* until its ports are known.

### Preset entries

A component can offer ready-configured entries beside its own, for example
one per data source the host provides, so a node placed from one works
without typing its config. `palette_presets` takes the editor's `context` and
returns a list of dicts with a `title` and a `config`, and optionally a
`description`, a `tooltip`, `tags` and an `icon`:

```python
def table_presets(context):
    return [
        {
            "title": f"{table} ({ref})",
            "tooltip": f"Source {ref}, table {table}",
            "config": {"ref": ref, "table": table},
        }
        for ref, source in context.get("sources", {}).items()
        for table in source.tables
    ]


@register(component=True, title="Table", config=["ref", "table"], palette_presets=table_presets)
class Table(pn.viewable.Viewer):
    ...
```

Preset entries sit after their component with its icon and port summary, are
searched by their title and tags, and can be clicked, dragged or dropped on a
port like any entry. The command palette (`Ctrl`/`Cmd`+`K`) offers them too
while a dashboard is edited. The editor asks the callable again only when its
`context` changes, including a value added to or removed from a dict in it,
and searching filters the entries it has. A preset's config must be
JSON-serializable; give a preset an `id` when its title or config may change
while it should stay the same entry. A failing callable offers no presets.
Components found by scanning a project directory show their presets once
imported, which the app does when a dashboard is opened for editing.

### Built-in widgets and views

Unless `include_builtin_components=False`, every editor offers built-in
components beside the project's: the controls and views below under the
`Widgets/` id prefix, the text views under `Text/`, the
[Filter by selection](link-selections.md) node, the [Model and gate
nodes](model-nodes.md) under `Models/` and the [Tool node](tool-nodes.md).
[Sources/WebTable](web-tables.md) publishes a saved snapshot on its
`table` DataFrame output. Editors can search and refresh from the inspector
when the project enables web access.

The inputs of the widgets are optional: a control uses its configured options
or bounds until something is wired to them.

| Component | Inputs | Output | Notes |
|-----------|--------|--------|-------|
| Select | `options` (List) | `selected` | Dropdown, optionally searchable |
| MultiChoice | `options` (List) | `selected` (List) | Any number of values |
| Radio Group | `options` (List) | `selected` | Radio buttons or a row of toggle buttons |
| Slider | `start`, `end` (Number) | `selected` (Number) | Integer or float, from the bounds and step |
| Range Slider | `start`, `end` (Number) | `selected` (Range) | Starts on the whole range and follows the bounds while it is whole |
| Number Input | `start`, `end` (Number) | `selected` (Number) | None while the field is empty |
| Date Range | `start`, `end` (Date) | `selected` (DateRange) | A tuple of two dates; see below |
| Toggle | | `checked` (Boolean) | A switch or a checkbox |
| Text Input | | `text` (String) | Sent on Enter or blur, or on every keystroke with `update_on: typing` |
| KPI | `value`, `reference` (Number) | | A headline number, its change from the reference and threshold colors |
| Image | `url` (String) | | An http(s), relative or base64 image data URL; other schemes are not shown |

Dashboards store config as JSON, so the Date Range keeps its dates as ISO
strings (`YYYY-MM-DD`). Its `default_period` is either relative to the day the
dashboard is opened (`last_7_days`, `last_30_days`, `last_90_days`,
`last_365_days`, `month_to_date`, `year_to_date`), `all` for the span between
its bounds, or `custom` for `custom_start` and `custom_end`. The KPI's `format`
is a Python format spec such as `,.0f` or `.1%`, and `thresholds` is a list of
ascending `[limit, color]` pairs. The inspector edits the format with a list of
named formats (whole number, one decimal, percent, ...) plus a checked custom
spec, and the thresholds as rows of a limit and a theme or custom color. Your own
components get the same editors by marking a param with
`metadata={"flowdash": {"widget": "format"}}` (a text param) or
`{"widget": "thresholds"}` (a list param).

### Optional explorer views

Two explorer views are never picked for you, and the assistant only places
them when asked to by name: `Views/Perspective` (a pivot table and chart grid)
and `Views/GraphicWalker` (a drag-and-drop chart builder, `pip install
'panel-flowdash[graphic-walker]'`). Perspective uses the `panel-perspective`
package when it is installed and Panel's own Perspective pane otherwise; a
view saved with one loads with the other. GraphicWalker is only offered where
`panel-graphic-walker` is installed. Both take any
DataFrame, Narwhals frame or Queryable on `data`, follow the dashboard's global
filters and linked selections, and load at most `row_limit` rows (100,000 by
default); a note under the view says when the rows were cut.

Anyone who can see the dashboard can explore in them. An editor keeps what
they built with the view's *Save view* button, which writes it to the node's
`spec`; the dashboard is saved as usual and reloads with it. The spec only
takes an allowlist of keys: for Perspective `plugin`, `plugin_config`,
`columns`, `group_by`, `split_by`, `sort`, `filters`, `aggregates`,
`expressions`, `theme`, `title`, `editable` and `selectable`; for
GraphicWalker `charts` (the list of charts its editor exports), `theme_key`
and `tab`. A spec with any other key is refused. GraphicWalker computes its
charts in the browser over the rows it was sent, so no chart query from the
browser runs on the server, and the browser cannot change its settings. In a
report export a plain Perspective grid becomes a table of its rows; a grid with
saved filters, sorting or expressions, a pivot, a Perspective chart and
GraphicWalker are left out as interactive.

---

## Slow components and the event loop

A page's `app` function is called in a worker thread, but a component's is not.
FlowDash calls a sync component function on the server's event loop when the
node is placed, so the outputs it publishes and the watchers it sets up on
`config` exist before saved edges are reconnected, and the dataflow graph, which
is not thread-safe, is only ever touched from one thread. While the function
runs, every session served by the process waits.

Keep sync component functions quick and move slow work (queries, file reads,
model loading) out of them:

- make the function `async def` and `await` the slow call, for example with
  `await asyncio.to_thread(load_data, ticker)`; FlowDash awaits it on the event
  loop when the tile renders,
- or bind the slow part to the inputs with `pn.bind` and let it run per update
  from an async function or generator.

Publish outputs (assign to `config`) from the event loop, not from a thread you
start yourself.

---

## Using Viewer subclasses

Panel `Viewer` subclasses work as components without needing explicit port
declarations; a plain `param.Parameterized` class has no view and is refused
as a component. FlowDash introspects a Viewer's params and `@param.output`
decorators automatically:

```python
import param
import panel as pn
from panel_flowdash import register

@register(component=True)
class StockFilter(pn.viewable.Viewer):
    ticker = param.String(default="AAPL")
    start_date = param.Date()

    @param.output(param.DataFrame)
    def filtered_data(self):
        ...

    def __panel__(self):
        return pn.Column(
            pn.widgets.TextInput.from_param(self.param.ticker),
            pn.widgets.DatePicker.from_param(self.param.start_date),
        )
```

Here `ticker` and `start_date` become inputs and `filtered_data` an output;
base params such as `name` and `loading` are left out. See
[Automatic introspection from Viewer classes](define-ports.md#automatic-introspection-from-viewer-classes).

A `Viewable`, such as a `JSComponent` or a subclass of a Panel pane or widget,
is its own view. The params it declares itself are its inputs, as on a Viewer;
the params of the Panel classes it builds on (a pane's `object`, a widget's
`value`, `disabled` and so on) are not:

```python
from panel.custom import JSComponent

@register(component=True)
class Gauge(JSComponent):
    value = param.Number(default=0)

    _esm = "gauge.js"
```

Redeclare an inherited param on your class to make it an input.

A Parameter can also be an output, see
[Outputs from Parameters](define-ports.md#outputs-from-parameters).

### Async outputs

An output method may be `async def` (or an async generator) for slow work such
as a query. A change to its inputs while a run is still going cancels that run
at its next `await`, and only the newest result is published. Code running in
`asyncio.to_thread` cannot be interrupted, so it runs to the end and its result
is dropped.

While an async output runs, its node and every node downstream of it are
*pending*: the node card and tile say "Updating", the canvas status bar counts
them, and the agent's preview reports them `pending` rather than showing the
previous values as current. `DashboardOps.node_output` refuses a pending output
with `OutputUnavailable(status="pending")`. To wait until everything has
settled, for example in a test or a tool, await `DashboardOps.settled`:

```python
async def msft_prices(ops):
    ops.set_inputs("prices", {"ticker": "MSFT"})
    assert await ops.settled(timeout=10)
    return ops.node_output("prices.filtered_data")
```

It returns False instead of raising when the timeout passes first, and
`ops.pending()` then names the nodes still computing. An async generator
settles each time it yields, so a live feed does not keep the dashboard pending.

### Updating a view in place

When a control changes, FlowDash sends the updates of every tile downstream to
the browser together, so they all change in the same frame. Each tile then
changes as much as its component's view does. A view that builds new panes on
every update, by returning them from a `pn.bind` or `param.depends` function,
is replaced as a whole: the tile empties for a moment and its charts, maps and
tables are drawn again from scratch. Build the panes once and bind what changes
to their parameters instead:

```python
class Summary(pn.viewable.Viewer):
    turbines = param.DataFrame(default=None, allow_None=True)

    def _count(self, df):
        return "Waiting for data" if df is None else f"{len(df):,} turbines"

    def _spec(self, df):
        return None if df is None else {"data": {"values": df}, "mark": "bar"}

    def __panel__(self):
        return pn.Column(
            pn.pane.Markdown(pn.bind(self._count, self.param.turbines)),
            pn.pane.Vega(pn.bind(self._spec, self.param.turbines)),
        )
```

A Vega pane given a spec in which only the data values changed passes the new
values to the chart it already draws, and a Tabulator or deck.gl pane updates
its data the same way. Toggle `visible` to swap in a message while there is
nothing to show. The views of the
[wind energy example](../examples/wind-energy.md) follow this pattern.

Sending the updates together means the tiles fed by one output wait for each
other. When the change does not come from a widget in the browser, for example
from a `Viewer` control's parameter, an automatic refresh or a server started
with `--num-threads`, a slow sync consumer delays every other tile fed by the
same output until it returns, and its loading spinner never shows, since the
spinner is turned on and off before anything is sent. Make components that do
slow work per update `async`, as described in
[Slow components and the event loop](#slow-components-and-the-event-loop), so
the fast tiles update at once and the slow one shows its spinner while it
works. This applies per output: tiles fed by different outputs, or by one
component setting several outputs at once, are sent output by output.

### Previewing a component on the canvas

When the dashboard's `node_previews` setting is on (see
[Dashboard Settings](dashboard-settings.md#settings)), or the previews button
under the canvas is pressed, each card on the wiring canvas previews its
component's current value below its ports. It previews the first
output holding a value, or for a component without outputs the first input
holding one: a DataFrame as its first rows and columns, numbers as a
sparkline, a list as chips, a dict as a few `key: value` lines and anything
else as one line of text. Charts are named rather than drawn, e.g.
"HoloViews Curve of y over x" or "Bokeh figure".

A `Viewer` component can supply its own preview by defining
`__flowdash_preview__`:

```python
class Note(pn.viewable.Viewer):
    text = param.String(default="")

    def __flowdash_preview__(self):
        return self.text

    def __panel__(self):
        return pn.pane.Markdown(self.param.text)
```

The hook is called on the live component instance, with an `output` keyword
naming the port to preview if it accepts one. It returns one of:

- `None` or a blank string, to keep the default preview of the component's ports.
- A `str`, shown on the card as plain text, up to three lines, and in the
  inspector's Data tab and the code panel's result as a caption. It is never
  rendered as HTML. On the card it is not rendered as Markdown either; in the
  Data tab and the code panel, text with Markdown structure (a heading, a list,
  a table, bold text, a link or inline code) is.
- Any other value, previewed as if an output held it: a DataFrame as a table,
  a list of numbers as a sparkline and so on.

The preview is refreshed when the component's ports or any of its parameters
change. Several changes in quick succession, such as a slider being dragged,
lead to one call shortly after the first, and the hook is not called at all
while previews are off. Keep it cheap and free of side effects. Inside the
hook, `panel_flowdash.preview_context()` says who asks (`"card"`, `"popout"`,
`"inspector"` or `"code_panel"`) and `preview_off_loop()` is True when it runs
on FlowDash's preview worker thread, where a short query may block. If it raises,
the error is logged and the default preview is shown. Function components
have no instance and so no hook.

### Showing what defines a component in the Spec tab

The inspector's Spec tab edits a node's code or spec field. You can dock the
inspector on the right or below the canvas. A component without a code or spec
field, such as a data source configured by name, can show a read-only definition
instead by implementing `__flowdash_definition__`:

```python
class FileSource(pn.viewable.Viewer):
    path = param.String(default="data.csv")

    def __flowdash_definition__(self):
        return "yaml", f"type: file\ntables:\n  data: {self.path}\n"
```

The hook takes no arguments and returns a `(language, text)` tuple, where the
language is an Ace mode such as `"yaml"`, `"json"` or `"sql"`, or `None` to
keep the panel's "Nothing to edit" state. The text is shown with highlighting,
selectable and copyable, and is asked for again whenever the component's
outputs change. If the hook raises or returns anything else, the error is
logged and nothing is shown.

### Exporting a component in a report

**Export** in the Report view writes the report as HTML, PDF, Word, Markdown or a
Jupyter notebook, with each node as it is now. Without help a node is read from the
panes its tile shows: Vega and Vega-Lite charts become images (through
`vl-convert-python`), tables and DataFrames their first 50 rows, Markdown and text
their text, and anything else, such as a map, a note saying it is left out. A
component can say what it exports by defining `__export__`:

```python
from panel_flowdash.export import KPI


class Revenue(pn.viewable.Viewer):
    total = param.Number(default=0)

    def __export__(self, ctx):
        return KPI(label="Revenue", value=f"${self.total:,.0f}")

    def __panel__(self):
        return pn.indicators.Number(value=self.param.total, name="Revenue")
```

The hook is called on the live instance once its inputs have settled, and returns one
block of [`panel_flowdash.export`][panel_flowdash.export] (`Heading`, `Text`, `KPI`, `Chart`, `Table`, `Image`,
`Code` or `Placeholder`), a list of them, or `None` to be read from its view.
`ctx.chart(spec)` draws a Vega-Lite spec as the format needs and `ctx.table(frame)`
takes a DataFrame's first `ctx.max_rows` rows; `ctx.format` names the format being
written. Write values as text yourself: the export never writes an object's `repr`,
and a hook that raises is left out with a note, its message never shown.

A hook that draws its own image sizes it from the node's block in the format being
written, `ctx.width_in`, `ctx.height_in` and `ctx.dpi` (see
[`ExportContext`](../reference/generated/hooks.md#exportcontext)), so it fills the block
and its text is drawn at the size it is read at:

```python
import io

import panel as pn
import param
from matplotlib.figure import Figure

from panel_flowdash.export import Chart


class Embedding(pn.viewable.Viewer):
    points = param.DataFrame()

    def __export__(self, ctx):
        figure = Figure(figsize=(ctx.width_in, ctx.height_in), dpi=ctx.dpi)
        figure.add_subplot().scatter(self.points.x, self.points.y, s=1)
        buffer = io.BytesIO()
        figure.savefig(buffer, format="png")
        return Chart(png=buffer.getvalue())
```

| Format | Width | Height at most | Resolution |
|---|---|---|---|
| HTML, Markdown, notebook | 796 px (8.3 in), the page's column | none | 144 dpi |
| PDF | 673 px (7 in), A4 less 16 mm margins | 986 px (10.3 in) | 200 dpi |
| Word | 576 px (6 in), Letter less 1.25 in margins | 864 px (9 in) | 200 dpi |

The height is the block's height in the Report view, where the column is 780 px wide,
scaled to the format's width so the block keeps its shape: a height set by resizing the
block, else its tile's height in the layout, else the component's default height, else
320 px.

---

## Decorator overrides on Viewer classes

When you decorate a Viewer with explicit `provides` or `requires`, the decorator
values take precedence over introspection:

```python
@register(
    component=True,
    provides=[{"key": "result", "type": "DataFrame"}],
    requires=[{"key": "query", "type": "str"}],
)
class QueryRunner(pn.viewable.Viewer):
    query = param.String()
    timeout = param.Integer(default=30)

    @param.output(param.DataFrame)
    def result(self):
        ...
```

Here only `query` is exposed as an input (not `timeout`), and `result` is the
sole output, regardless of any other `@param.output` decorators or Parameters
declared as outputs in metadata.

---

## Adjusting config when an edge is connected

A Viewer or Viewable component can change its own config when a new edge is
wired into it, for example to clear a fallback that the connected input
replaces. Define `on_connect(self, port, upstream)`: `port` is the input that
was connected and `upstream` an `Upstream` describing the output it reads
(`node`, `component_id`, `port`, `type` and its current `value`). Return a dict
of config changes, or None:

```python
@register(component=True, config=["ref", "table"])
class Table(pn.viewable.Viewer):
    source = param.Parameter()
    ref = param.String(default="")
    table = param.String(default="")

    def on_connect(self, port, upstream):
        if port == "source" and self.ref:
            return {"ref": ""}

    def __panel__(self):
        ...
```

Define it as a plain (sync) method; an `async def` hook is ignored with a
warning. FlowDash calls it after an edge is drawn on the canvas, a component is
dropped onto a port from the palette, a transform is offered for an edge, or
the agent connects one. Replacing the upstream node moves its edges onto the
new node, and each of those counts as a new connection too, so a hook that
resets something runs again when its input is re-wired. The changes go
through the normal config path in the same edit as the connection: they are
saved, shown in the edit history and undone together with it. Only config
fields can change; other names are logged and ignored, and an exception from
the hook is logged and leaves the connection in place. It is not called when a
saved dashboard loads, an undo or restore brings back edges, or code calls
`FlowDash.connect` without `adjust_target=True`. Return the changes rather than
setting the params yourself, so they are recorded as config.

---

## Opening a dialog from a component

A component that needs a modal, such as a confirmation before saving or a details view, should not create a `Dialog` inside its own tile. `panel_flowdash.util` provides one dialog per session instead, shared by every component on the page:

```python
import panel as pn
from panel_flowdash import register
from panel_flowdash.util import confirm, open_dialog


@register(component=True, page=False)
def editor(config):
    def save(_event):
        ...

    def ask_to_save(_event):
        confirm("Save changes?", pn.pane.Markdown("This overwrites the stored copy."), on_confirm=save)

    def show_details(_event):
        open_dialog("Details", pn.Column(...))

    return pn.Row(
        pn.ui.Button(label="Save", on_click=ask_to_save),
        pn.ui.Button(label="Details", on_click=show_details),
    )
```

`open_dialog(title, content)` shows `content` and replaces whatever the dialog showed before. The user can dismiss it with the close button, the Escape key or a click outside it, and `close_dialog()` dismisses it from code.

`confirm(title, content=None, *, on_confirm, on_cancel=None)` asks a question. Opening it never runs anything. *Confirm* closes the dialog and then calls `on_confirm(event)`, so the handler can open another dialog. *Cancel* closes it and calls `on_cancel(event)` if given. A confirmation can only be answered with its buttons, and only the first click counts, so a double click does not run the action twice. Handlers may be coroutine functions. Set `confirm_label` and `cancel_label` to rename the buttons, and `width` (`"xs"` to `"xl"`) on either function to change the dialog's maximum width.

If a second `open_dialog` or `confirm` replaces an unanswered confirmation, that counts as *Cancel*: `on_cancel(None)` is called once the replacement is shown, so code awaiting the answer never waits forever, and a dialog `on_cancel` opens replaces the replacement in turn.

`FlowDashApp` places the dialog on every page and closes it when the user navigates to another page, which drops an unanswered confirmation. Outside a served session (a plain script, a unit test, a notebook) there is no dialog to show: `open_dialog` and `confirm` log a warning and do nothing, as `notify` falls back to the logger, so a `confirm` handler never runs without an answer. To embed the editor in your own page, see [Embed the Editor](embed-the-editor.md#where-the-page-dialog-goes).

---

## Knowing why a component is created

FlowDash creates a component whenever a node appears on the canvas, not only
when someone adds one. `placement_context()` tells the component why, from its
`__init__` or function body:

| Value       | When                                                                              |
|-------------|-----------------------------------------------------------------------------------|
| `"new"`     | The node was just added: from the palette, by `add_component`, or by the agent    |
| `"load"`    | A dashboard is being opened, imported or replaced, so the node has saved settings |
| `"restore"` | Undo, redo or restoring a version brings the node back as it was                  |
| `None`      | FlowDash is not creating the component, e.g. it is rendered on its own            |

A component that fills in a starting point of its own, such as a default
query, gives it to the node with `FlowDash.set_default`, not by setting its own
param: a param set on the instance only changes what that instance shows,
while `set_default` writes the node's config, which is saved with the
dashboard and comes back when it is reopened:

```python
import panel as pn
import param

from panel_flowdash import current_dashboard, current_node_id, placement_context, register


@register(component=True, config=["sql"])
class Query(pn.viewable.Viewer):
    sql = param.String(default="")

    def __init__(self, **params):
        super().__init__(**params)
        if placement_context() == "new":
            current_dashboard().set_default(
                current_node_id(), {"sql": "SELECT * FROM sales LIMIT 100"}
            )

    def __panel__(self):
        return pn.pane.Markdown(self.param.sql)
```

The rule is a default only for a `"new"` node whose config is still empty.
Nodes the agent adds, duplicates and nodes copied from Explore are `"new"` too
but arrive configured, so `set_default` only fills fields still at their
declared default. A node that `replace_yaml` adds reports `"load"`, and
`set_default` changes nothing while a dashboard is loaded or a version
restored, nor for viewers or in a preview. Its return value says whether a
field took the default.

The default is part of the edit that brought it about, so one undo takes back
both. Set in `__init__` or a function body, it belongs to the placement. A
component can also wait for its inputs, e.g. to derive a default from the
columns of a table it is connected to, and call
`set_default(editor.node_id(self), ...)` when they arrive: during a connection
the default is recorded with it, and when an input arrives on its own the
default is recorded as a config edit once the session's current event is
handled.

`FlowDash.code_panel_node` holds the id of the node shown in the Spec tab, or
`None`. Bind to `editor.param.code_panel_node` to hide an "Edit spec" button
while the tab already shows that node.

The reason belongs to the creation of that one node: a node the component adds
while it is created is `"new"` again, and placements in other sessions and
threads have their own. It is a context variable, so code running elsewhere
sees `None`: a thread the component starts, and work handed to
`loop.run_in_executor` or a `ThreadPoolExecutor`, which do not copy the
context. On free-threaded Python a new thread starts with a copy of its
starter's context, so there a thread the component starts, or a pool thread
its work starts, sees the reason too. `asyncio.to_thread` copies it, so a
function it runs sees the reason. When in doubt, read it once in `__init__`
and pass the value on. An async function body sees it while it runs, but a
callback or an output that runs later does not.

---

## Releasing resources when a component is removed

FlowDash creates one instance of a Viewer component per node. When that node
goes away, FlowDash calls the instance's `dispose()` method if it defines one,
so a component holding a periodic callback, a connection or a watcher on some
long-lived object can let go of it:

```python
@register(component=True)
class LivePrice(pn.viewable.Viewer):
    ticker = param.String(default="AAPL")
    price = param.Number()

    def __init__(self, **params):
        super().__init__(**params)
        self._poll = pn.state.add_periodic_callback(self._refresh, period=1000)

    def _refresh(self):
        self.price = fetch_price(self.ticker)

    def dispose(self):
        self._poll.stop()

    def __panel__(self):
        return pn.indicators.Number.from_param(self.param.price, name=self.ticker)
```

`dispose()` is called once per instance, whichever way the node leaves:

- it is deleted on the canvas or removed with `FlowDash.remove_component()`
- the canvas is cleared, or replaced by loading, importing or creating a dashboard
- the server session the editor was created in ends, or `FlowDash.dispose()`
  is called
- placing the node fails after the instance was created, e.g. because
  `__panel__` raised

By the time it runs, the node's view has left the canvas and the tile grid, and
the node is disconnected from the dataflow graph: its inputs no longer receive
values and anything it sets on its outputs no longer reaches downstream nodes. It may be `async`, in which case it is awaited
on the event loop. An exception raised by `dispose()` is logged and does not
stop the node, or any other node, from being removed.

Changing a node's configuration updates the existing instance rather than
replacing it, so it does not trigger `dispose()`. The hook only applies to
Viewer components; a decorated function is called rather than instantiated, so
FlowDash holds no object of its own to dispose.

### When the session ends

An editor created inside a server session registers itself with that session
and disposes its components when the session ends. At that point Bokeh has
already destroyed the session's Document and `pn.state.curdoc` is `None`, so
`dispose()` should only release resources and not touch the UI. Periodic
callbacks registered with the document through `pn.state.add_periodic_callback`
have already been stopped by Panel by then.

The editor is tied to the session it was created in. An editor built inside one
session and shared with others, e.g. through `pn.state.as_cached`, has its
components disposed when that first session ends. An editor meant to be shared
across sessions must be built outside a session, or its owner must call
`FlowDash.dispose()`.

Nothing is disposed automatically in a notebook, under pyodide, or for an editor
built outside a server session. Call `FlowDash.dispose()` yourself there when
the editor is no longer needed; it clears the canvas and disposes every placed
component, and leaves an empty editor that can still be used.

---

## Renaming components and ports

Saved dashboards refer to components by id (`<Section>/<name>`, derived from
the module path) and to ports and config fields by name. Moving a module,
renaming a component or renaming a port would leave old dashboards pointing
at names that no longer exist. Declare the former names instead and old
dashboards keep loading:

```python
@register(
    component=True,
    aliases=["Finance/stock_filter"],   # the id before the module moved
    port_aliases={"ticker": "symbol"},  # the input used to be called "ticker"
    requires=[{"key": "symbol", "type": "str"}],
)
def app(config):
    ...
```

A Viewer can also declare a former name on the Parameter itself:

```python
class Report(pn.viewable.Viewer):
    symbol = param.String(metadata={"flowdash": {"aliases": ["ticker"]}})
```

Former names are resolved when a dashboard is loaded or imported: component
ids on its items, port names on its edges and keys of the item's config. The
next save writes the current names. A registered id or a live port name always
wins over an alias, so an alias can never redirect something that still
exists. Keep `aliases` literal (a list of strings) so that a project directory
scan can see it before the module is imported.

---

## Project directory layout

`flowdash serve` scans one level of subdirectories of the project as
sections and imports each module there that exports an `app` decorated with
`@register`; files and directories starting with `.` or `_` are skipped. A
module's id, which saved dashboards store, is `"<Section>/<module_name>"`,
e.g. `"Views/kpi"`. See
[Project structure requirements](serve-project.md#project-structure-requirements)
and [Serving a package](serve-project.md#serving-a-package).

---

## Components from an installed library

A package can ship FlowDash components for other projects to use. Name the
library and the editor offers its components next to the project's own:

```python
# my_project/__init__.py, read by `flowdash serve`
component_libraries = ["my_library"]
```

```bash
flowdash serve my_project/ --component-library my_library
```

```python
from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp

app = FlowDashApp(
    project_dir="my_project", store=AssetStore("my_project/assets.db"), component_libraries=["my_library"]
)
```

Each entry is a module name or `module:attribute`. A module offers what its
`__flowdash_components__` attribute holds, or, without one, every object it
exports that `@register` marks as a component: the names in its `__all__`, or
without that, the public names defined in the module or its submodules, so
components it merely imports from elsewhere are not offered again. A facade
module that only re-exports components lists them in `__all__` or
`__flowdash_components__`. `module:attribute` names a mapping of component id
to component, a list of components or a single one. Ids come from the
mapping's keys, or else are `<module>/<name>`, where `<module>` is the last
part of the name of the module that defines the component.

To publish components from your own package, decorate them with
`@register(component=True)` and declare the ids you want saved dashboards to
store:

```python
# my_library/__init__.py
from .views import RevenueChart, top_customers

__flowdash_components__ = {
    "Revenue/chart": RevenueChart,
    "Revenue/top_customers": top_customers,
}
```

Libraries add components only: a component registered with `page=True` is not
served as a page. Permissions from `@register` and the editor's
`authorize_component` apply to them as to the project's components. Every
object a library names must carry `@register` metadata, and the app refuses to
start when a library does not import, offers nothing or gives two components
one id.

A library's components are in its [namespace](#namespaces): the module's
`__flowdash_namespace__`, else its top-level package (`my_library`), or the
one an entry names with `namespace=module`, e.g.
`"revenue=my_library:COMPONENTS"` or
`flowdash serve my_project/ --component-library revenue=my_library`. A
library may offer an id the project, the built-in components or another
library offers too; it is then named by its qualified id. Two libraries in one
namespace must not offer the same id, since letting one replace the other
would change what saved dashboards load, and the same goes for
[former ids](#renaming-components-and-ports) in a namespace.

A library can also give the AI agents tools for its components. Its
`__flowdash_agent_tools__` holds `AgentTools`, toolsets, a list of them, or a
function without arguments returning them, which keeps importing the library free
of pydantic-ai; FlowDash calls it once and offers the tools to the assistant and the
Explore agent of every app that serves the library (see
[Add tools to both agents](enable-the-agent.md#add-tools-to-both-agents)):

```python
# my_library/__init__.py
def __flowdash_agent_tools__():
    from panel_flowdash.agent import AgentTools

    from .agent import revenue_toolset

    return AgentTools(revenue_toolset(), places={"add_revenue_chart": "Revenue/chart"})
```

---

## Namespaces

Every component lives in a namespace: `core` for the built-in components, a
library's namespace for its components, and the project directory's for the
project's. A directory's namespace is the `namespace` its `__init__.py`
assigns, else its name as a slug (`my_project`); `core` and `flowdash` are
reserved, and a library may not use the project's namespace. Ids are unique
within a namespace, so two namespaces may both offer `Views/map`.

A plain id resolves through the app's namespaces in order: the project's, then
the libraries' in `component_libraries` order, then `core`. Project ids
shadow library ids, which shadow built-in ones. A shadowed component is named
by its qualified id, `<namespace>:<Section>/<name>`:

```yaml
nodes:
  map:
    component: Views/map             # the project's
  library_map:
    component: my_library:Views/map  # the library's
  select:
    component: core:Widgets/Select   # the built-in one, if the project has its own
```

Former ids resolve after current ones, in the same order. The palette shows a
shadowed component's namespace as a chip and its qualified id in the tooltip,
and the agent's catalogue lists it by its qualified id. Wherever FlowDash
writes an id (a placed node, a dashboard file, the `components:` section of
the project file) it writes the plain id when that resolves to the component
and the qualified one only when another namespace shadows it, so a project
whose ids are unique writes the same ids as before. Every place that reads ids
accepts both forms.

`flowdash serve` imports the project directory as the package
`flowdash_ns.<namespace>`, with its `__init__.py` as the package's init, and
puts nothing on `sys.path`. A section's modules are
`flowdash_ns.<namespace>.<Section>.<name>`, so two directories with a
`Views/` section never share modules. Import helpers and other sections from
the project's own modules relatively:

```python
# my_project/Views/map.py
from .._helpers import load_regions
from ..Sources.db import connection
```

A plain `from _helpers import load_regions` or `from Sources.db import
connection` still works while only one project directory in the process has a
`_helpers.py`, a `_helpers/` or a `Sources/` directory at its root and no
installed module has that name, and imports the same module object as the
relative form. With two such directories it raises a `ModuleNotFoundError`
naming both. `--package` keeps importing the project under the
installed package's name instead.
