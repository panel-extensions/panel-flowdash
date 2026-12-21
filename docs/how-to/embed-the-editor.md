# Embed the Editor

`FlowDashApp` is the full application: routing, navigation, pages, Browse,
authorization. Sometimes you want only the interesting part, the wiring canvas
and the layout editor, dropped into an app you are already building. That is
`FlowDash`.

```python
import panel as pn
from panel_flowdash import FlowDash, register


@register(component=True, page=False, title="Ticker", provides=[{"key": "ticker", "type": "str"}])
def ticker_select(config):
    select = pn.ui.Select(label="Ticker", options=["MSFT", "AAPL"])
    config.ticker = select.param.value
    return select


@register(component=True, page=False, title="Chart", requires=[{"key": "ticker", "type": "str"}])
def price_chart(config):
    return pn.ui.Markdown(pn.bind(lambda ticker: f"## {ticker} prices", config.param.ticker))


components = [ticker_select, price_chart]
editor = FlowDash(components)
editor.servable()
```

No project directory, no `flowdash serve`, no routes. `FlowDash` is a Panel
`Viewer`, so it composes into any layout, template or notebook.

---

## Declaring components

The `components` argument accepts whatever is convenient:

```python
# A single component
FlowDash(ticker_select)

# A list, mixing decorated functions and Viewer subclasses
FlowDash([ticker_select, price_chart, MyViewerComponent])

# Explicit ids, when you care what gets persisted
FlowDash({"Market/ticker": ticker_select, "Market/chart": price_chart})

# A project directory, scanned the way `flowdash serve` scans it
FlowDash("my_project")

# A project directory that is also an importable package
from pathlib import Path
from panel_flowdash.registry import build_registry
FlowDash(build_registry(Path("catalogue"), package="catalogue"))

# Any mix of the above
FlowDash(["my_project", ticker_select, {"Market/chart": price_chart}])
```

Components need not be decorated at all. A plain `Viewer` subclass registers as
a component, with its params as input ports and its `@param.output()` methods as
output ports:

```python
import param
from panel.viewable import Viewer


class Shouter(Viewer):
    ticker = param.String()

    @param.output(param.String)
    def shouted(self):
        return self.ticker.upper()

    def __panel__(self):
        return self.ticker
```

Without explicit ids, a component's id is derived from the module that defines
it, so `ticker_select` in `market.py` becomes `market/ticker_select`. Ids are
persisted with the dashboard, so pass a mapping of explicit ids if the defining
module might move.

---

## Building a dashboard in code

Everything the canvas does by drag-and-drop is available as a method:

```python
editor = FlowDash({"Market/ticker": ticker_select, "Market/chart": price_chart})

src = editor.add_component("Market/ticker", position=(0, 0))
dst = editor.add_component("Market/chart", position=(350, 0))
result = editor.connect(src, "ticker", dst, "ticker")
```

`add_component` returns the new instance's id, which is what `connect`,
`disconnect` and `remove_component` take. `connect` returns `True` on success,
or a message explaining the rejection, so wiring mistakes surface as values
rather than exceptions:

```python
if result is not True:
    print(f"Rejected: {result}")   # unknown port, type mismatch, cycle, occupied input
```

The live dataflow is reachable through `editor.graph`, which is useful in tests
and for driving the dashboard from outside:

```python
editor.graph.get_state(src).ticker = "AAPL"
```

---

## Persistence

With no `store`, the editor is ephemeral: `save` builds the model and hands it
back for you to persist however you like.

```python
model = editor.save(title="Sales Overview")
```

Pass a `store` and the editor persists for you. A path is coerced into a SQLite
store; `MemoryAssetStore` keeps everything in process, which is what you
want in tests.

```python
from panel_flowdash import FlowDash, MemoryAssetStore

store = MemoryAssetStore()  # or use "assets.db" to save to disk
editor = FlowDash(components, store=store)
```

Then the usual lifecycle applies:

```python
editor.new_dashboard("Sales Overview")   # create and start empty
editor.save()                            # persist the canvas
editor.load("Sales Overview")            # by id or title
```

To move a dashboard between editors, or to persist to something that is not a
`BaseAssetStore` at all, go through the model:

```python
model = editor.to_model(title="Snapshot")
other_editor = FlowDash(components)
other_editor.load_model(model)
```

`to_model` returns a detached `AssetModel`, so later edits to the canvas do
not mutate it. Items whose component the editor does not offer, and edges that
no longer fit, do not abort the load: they are kept as placeholders and saved
back unchanged, see
[Items that cannot be restored](persist-dashboards.md#items-that-cannot-be-restored).
On a live server prefer `await editor.load_model_async(model)`, which imports
the model's components off the event loop.

Watch `dirty` to prompt before discarding work, and `saved` to react to a
successful save:

```python
editor.param.watch(lambda e: print("unsaved changes" if e.new else "clean"), "dirty")
editor.param.watch(lambda e: print("saved"), "saved")
```

---

## Editing, viewing and previewing

These parameters control what the user sees:

| Param | Default | Effect |
|-------|---------|--------|
| `surface` | `"workspace"` | `"workspace"` shows the canvas or tile grid, `"explore"` the Explore view of the dashboard's turns, `"report"` the Report view. |
| `mode` | `"wiring"` | In the workspace while editing, `"wiring"` shows the ReactFlow canvas and `"dashboard"` shows the tile grid. |
| `split` | `False` | Set `mode="dashboard", split=True` to show the canvas and tile grid side by side on wide screens. |
| `editable` | `True` | When `False` the side panel is hidden and the grid is locked, giving a pure dashboard view. |
| `preview` | `False` | Locks the grid without leaving edit mode, to see the dashboard as an end user does. |

So a read-only dashboard viewer is just:

```python
FlowDash(components, store=store, dashboard="Sales Overview", editable=False)
```

Passing `dashboard=` at construction loads it immediately, either as a
`AssetModel` or, when a store is configured, as an id or title.

On the wiring canvas each component is a compact card: its icon and title, a
status dot, its ports labelled with their types (required inputs are marked
with `*`) and a one-line summary of its current value, such as the rows and
columns of a DataFrame or a widget's selection. The component itself is only
rendered in the tile grid. Selecting a card opens it in the inspector on the
right, shared by *Dataflow*, *Layout* and split view. Its
*Settings*, *Spec*, *Data*, *Tile* and *History* tabs hold the config form (or
your `config_editor`) and the inputs wired to it, the code panel, the data it
currently outputs, how its tile is shown on the dashboard and, for a node the
assistant made, its history; its menu has *Remove from dashboard*. Each kind of
component (source, transform, view, widget) opens on the tab you last used for
that kind. With nothing selected the inspector summarizes
the dashboard and lists its issues. The status bar under the canvas counts the
components, connections and issues; clicking the issue count selects the
first component with one. The canvas follows the page's light or dark theme.

Set `read_only=True` for someone who may only view the dashboard: the editor
refuses the Edit action, ignores changes sent from the page (wiring, configs, code,
adding, importing or clearing components) and Download, and `save` raises
`RuntimeError`. This is the seam for your own authorization logic, and it is
exactly what `FlowDashApp` uses to enforce per-dashboard permissions.

---

## Inspecting outputs

On the wiring canvas, clicking a port opens a popup with the value it currently carries (set `popup_trigger="hover"` to open it on hover instead). A viewer of a dashboard has no canvas, which is when someone asks where a number comes from. Set `inspect_outputs=True` to give each tile in the dashboard grid an Inspect action next to its Expand action. Unless the dashboard shows [tile titles](dashboard-settings.md), the actions float over the tile's top-right corner on hover or keyboard focus and take no space:

```python
editor = FlowDash(
    components, store=store, dashboard="Sales Overview", editable=False, inspect_outputs=True
)
```

In a `FlowDashApp`, pass it through `editor_options={"inspect_outputs": True}`. It is off by default, so existing dashboards look the same.

The dialog shows values the tile itself may not display, such as the full DataFrame behind a chart, so by default only people who may edit the dashboard get the button. The editor treats a `read_only` session as a viewer and hides the button there; `FlowDashApp` sets `read_only` for everyone who is not the owner, an editor or an administrator of the dashboard (see [Manage Permissions](manage-permissions.md)). To open inspection to viewers of one dashboard, turn on its **Viewers can inspect outputs** setting, `settings.viewers_can_inspect`, which is saved with the dashboard like any other [setting](dashboard-settings.md). While it is off, viewers also get no **Duplicate** or **Download as file** for the dashboard, since a copy of their own would show them everything inspection does. A standalone `FlowDash` that is not `read_only` shows the button to everyone who sees it.

The action appears on tiles whose component has at least one output port, and opens a side sheet on the right, titled with the tile's title. On a wide screen the dashboard makes room for the sheet, so the tile being inspected stays in view; on a phone the sheet covers the screen. The sheet has one tab per output with its status (computed, failed or no value yet), type, shape, the tiles it feeds and where the component's inputs come from. A DataFrame shows its columns with their dtypes and its first 10 rows and 8 columns, never the whole frame, with Download CSV for the full frame and Copy as Python for the first rows. Other values are rendered as in the port popups, as JSON, and every value goes through `value_repr` instead when you set one. The values are read when the action is used, so the sheet is a snapshot; inspect again to refresh it.

```python
editor = FlowDash(
    components,
    inspect_outputs=True,
    value_repr=lambda value: f"{value:,.2f}" if isinstance(value, float) else value,
)
```

The actions are hidden while tiles are being arranged, where the grid draws its own handles, and shown in view mode and in preview. Edit mode keeps its port popups. Components marked `sidebar=True` are not tiles and get no action. A tile still showing its placeholder because a required input is missing keeps the action, and the sheet then starts with a note naming the inputs it is waiting for.

A tile's More menu offers Show in editor, as does the message on a tile that could not update; the menu only appears when it has an entry. Set `show_in_editor` to a callable taking the tile's instance id, for example one that switches your page to edit mode. The action is offered in view mode while `show_in_editor` is set and `read_only` is False.

### Explaining an output

A `Viewer` component can add its own explanation, such as the inputs and the function that produced a value, by defining `__flowdash_inspect__`:

```python
class Total(pn.viewable.Viewer):
    rows = param.DataFrame()

    @param.output(param.Number)
    @param.depends("rows")
    def total(self):
        return self.rows["amount"].sum()

    def __flowdash_inspect__(self, port):
        if port == "total":
            return f"Sum of `amount` over {len(self.rows)} rows."
        return None

    def __panel__(self):
        ...
```

The hook is called once per output port while the sheet is built, on the live component instance. Return anything `pn.ui.panel` accepts, or `None` for an output you have nothing to add to. The result is shown below the value, which always stays visible. If the hook raises, the error is logged and a short error line replaces the explanation for that output, without affecting the others. Function components have no instance and so no hook.

---

## Labelling columns

The built-in views show a column under its name unless their spec gives it a
title. Set `column_labels` to a callable taking a column name and returning the
words to show instead, or None to keep the name, for example from your data
catalog's descriptions. A table uses the label as the column's header and a
chart as its axis, legend and tooltip title; the labels are applied when the
view draws and never saved in its spec, so changing `column_labels` redraws
the views with the new labels.

```python
editor = FlowDash(components, column_labels={"cap_mw": "Capacity (MW)"}.get)
```

## Fitting it into your own layout

In view mode (`editable=False`), the dashboard bar shows the title, health,
**Ask**, **Edit** (unless `read_only`), **Refresh** and **Full screen**.
**More actions** includes **Download as file**, **Download as YAML** and
**Settings** when your permissions allow them.

In edit mode, use **Dataflow** or **Layout** to switch views, or **Show the
dataflow beside** to see both. **More actions** includes **Import a file**
(JSON or YAML) and **Clear canvas**. **Discard** reloads the saved dashboard
and **Done** returns to view mode, asking before leaving unsaved changes.

Hide the bar with `toolbar=False` or add controls to both modes with
`toolbar_extra`. Small text buttons match the built-in actions:

```python
import panel as pn

share = pn.ui.Button(label="Share", icon="share", variant="text", size="small")
editor = FlowDash(components, toolbar_extra=[share])
```

Set `mode="dashboard", split=True` to show the canvas and the tile grid side by side with a draggable divider. Selecting a component on either side selects it on the other and in the inspector (clicking, dragging or resizing a tile whose node is out of view pans the canvas to it), and components added or removed on the canvas appear on the grid straight away. Tiles can be dragged, resized and hidden on the grid there as in the *Layout* tab, or sized from the inspector's *Tile* tab. The grid arranges the dashboard's main layout fitted to the pane, so what you arrange is the dashboard's own layout rather than one for a narrow screen. Collapsing a side with the divider's arrows switches to the tab of the side that is left. The browser remembers the pane sizes and [the view you choose for each dashboard](layout-and-sizing.md). Explicit `mode` and `split` settings take precedence. The inspector folds to its strip where it would leave the two panes less than 980 px together; a dot on the strip shows that something is selected.

Components registered with `sidebar=True` are kept out of the tile grid and
shown as controls above the tiles, or in a panel to their left with
`controls_position="left"`. Their views are also
published on the `sidebar` param. To render them wherever your layout wants them
instead, turn the controls bar off:

```python
editor = FlowDash(components, controls_bar=False)
sidebar = pn.ui.Column()
editor.param.watch(lambda e: sidebar.param.update(objects=list(e.new)), "sidebar")

pn.ui.Page(main=[editor], sidebar=[sidebar]).servable()
```

In full screen the editor fills the screen with the tiles and the controls bar
alone, hiding the dashboard bar and anything around the editor; see
[Full screen](serve-project.md#full-screen). The `fullscreen` param follows it
and can be set too. Set in response to a click, for example from a button's
`on_click`, it asks the browser for full screen; when the browser refuses, or
when it is set at load time or in the constructor, the editor covers the
browser window instead. It only applies in view mode. With `controls_bar=False`
the controls bar shows the `sidebar` views while in full screen, as nothing
around the editor is visible then, so take them out of your own layout while
`fullscreen` is on. With several editors on a page, <kbd>F</kbd> toggles the
one holding the focus, else the one in full screen.

Set `notifications=False` to route the editor's user-facing messages to the
logger instead of Panel notifications, which is what you want in a notebook or
under test.

### Where the page dialog goes

Components open modals with `open_dialog` and `confirm` from `panel_flowdash.util` (see [Register Components](register-components.md#opening-a-dialog-from-a-component)). Both use one `Dialog` per session, which `FlowDash` lays out in its own workspace, so an embedded editor needs nothing more.

If your page already shows the dialog, or you want it somewhere else, pass `include_page_dialog=False` to the editor and place `page_dialog()` yourself. A dialog can appear in only one layout, so do this for all but one editor on a page. Keep it out of a `Page` header, where Material UI recolors its children for the header:

```python
from panel_flowdash.util import page_dialog


def app():
    editor = FlowDash(components, include_page_dialog=False)
    return pn.ui.Page(main=[editor, page_dialog()])
```

The dialog belongs to the session that is current when the editor is built, so construct `FlowDash` inside the function Panel calls per session, not at import time.

### Your own dialogs in FlowDashApp

`FlowDashApp` lays out the page itself, so an app that wraps it has nowhere to put a `Dialog` of its own: in the page header, which Material UI recolors for its own palette in most navigation layouts, it would not match the page. Append it to `FlowDashApp.overlay` instead, a layout placed beside the main content of every page (dashboards, Browse, Ask, admin and your own sections) in the page's palette, so the dialog opens over the page and follows the light and dark theme:

```python
import panel as pn

from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp


def app():
    flowdash = FlowDashApp(project_dir="my_project", store=AssetStore("my_project/assets.db"))
    about = pn.ui.Dialog("Built by the data team.", title="About", open=False)
    flowdash.overlay.append(about)
    return flowdash
```

Use `open_dialog` and `confirm` for modals that belong to a component: they share the page dialog, which any component can replace and which closes when the user navigates. Use `overlay` for a dialog the embedder owns, such as an about box or a sign-in prompt, that keeps its own content and state across pages. The slot exists as soon as the app is constructed, outside a served session too, so tests can fill and inspect it.

---

## Loading components off the event loop

Components handed over as live objects need no import, so the editor is usable
the moment it is constructed. Components discovered by scanning a directory are
imported lazily on first use, which on a live server would block the event loop.
Await them explicitly during startup instead:

```python
editor = FlowDash("my_project")
pn.state.onload(editor.ensure_components_loaded_async)
```

---

## Configuring the editor inside FlowDashApp

`FlowDashApp` builds one `FlowDash` per session and reuses it for every
dashboard. Pass any `FlowDash` parameter to it through `editor_options`, the
editor counterpart of `page_options`:

```python
from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp

def summarize(value):
    return type(value).__name__


app = FlowDashApp(
    project_dir="my_project",
    store=AssetStore("my_project/assets.db"),
    editor_options={"value_repr": summarize, "popup_trigger": "hover"},
)
```

Entries override the defaults the app derives from its own parameters, such as
`breakpoints` and `notifications`. `toolbar_extra` items are placed after the
app's *Share* button rather than replacing it. `components`, `store`, `user`
and `include_page_dialog` are always supplied by the app (which lays out the
[page dialog](#where-the-page-dialog-goes) itself) and raise a `ValueError` if
given here, while
`dashboard`, `editable` and `read_only` are accepted but then driven by the
app's routing and permissions. Both options are read once at construction, so
changing them afterwards has no effect.

Set `notifications` and `include_builtin_components` on `FlowDashApp` rather
than in `editor_options`: the app reads its own values too, and overriding them
only on the editor leaves the two out of sync. When the app is served through
`build_routes`, every session receives the same `editor_options` dict, so any
Panel object in it (for example a `toolbar_extra` button) would be shared by
all sessions; create such objects in an `editor_class` subclass instead, as
shown below.

To substitute your own editor, subclass `FlowDash` and pass it as
`editor_class`; `editor_options` is then passed to that class:

```python
from panel_flowdash import AssetStore, FlowDash
from panel_flowdash.app import FlowDashApp


class MyFlowDash(FlowDash):
    ...


app = FlowDashApp(
    project_dir="my_project",
    store=AssetStore("my_project/assets.db"),
    editor_class=MyFlowDash,
)
```

A project served with `flowdash serve` sets `editor_class` and `editor_options`
as module attributes in its `__init__.py`, see
[Project configuration](serve-project.md#project-configuration).
