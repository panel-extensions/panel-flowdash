# Dashboard Settings and Refresh

Component config is stored per tile. Some values belong to the dashboard as a
whole instead, such as how often live data refreshes. FlowDash keeps these in
`FlowDash.settings`, saves them with the dashboard, and offers every component a
shared `refresh` signal.

---

## Settings

`FlowDash.settings` is a `param.Parameterized` instance filled from the loaded
dashboard. Its built-in parameters include `description`, a sentence or two on
what the dashboard shows (empty by default); `refresh_enabled`, which gives
viewers a way to refresh the dashboard and runs its schedule (off by default,
see [Refresh](#refresh)); `refresh_period`, the number of seconds between
automatic refreshes while `refresh_enabled` is on (the default of 0 turns
automatic refreshing off); and `viewers_can_inspect`, which opens output inspection to people who may
only view the dashboard (see [Inspecting outputs](embed-the-editor.md#inspecting-outputs)). `viewers_run_models` (off by default) lets them generate
and regenerate the answers of its [Model nodes](model-nodes.md), which
otherwise only editors run.

Two more control how tiles look in view mode. `tile_cards` (on by default) draws
each tile as a framed card; turn it off to render tiles as the components' own
views. `tile_titles` (off by default) adds a row with the tile's title and the
component's description to each card. Without it a tile's actions take no space:
Inspect, Expand and, when there is something to put in it, a More menu float
over the tile's top-right corner on hover or keyboard focus. Set the defaults
for dashboards that have not saved these settings with
`FlowDash(tile_cards=..., tile_titles=...)`, or through `editor_options` in a
`FlowDashApp`. `tile_cards` is only the default frame: a component registered
with `framed=False` (the built-in Divider and Heading) or `framed=True` keeps
its own, and each tile's **Frame** option in the Layout tab overrides both (see
[Layout & sizing](layout-and-sizing.md#tile-frames)). `controls_position` (`"top"` or `"left"`) places the dashboard's
controls above the tiles or in a panel to their left, defaulting to the editor's
`controls_position` (see [Layout & sizing](layout-and-sizing.md#controls)).
`header_layout` (`"compact"` or `"full"`) lays out the dashboard's title, health
and actions on one line, in a `FlowDashApp`'s top bar, or in a row of their own
with a large title over the description and the refresh time, defaulting to the
editor's `header_layout` (see [Serve a Project](serve-project.md#navigation)).
`node_previews` (off by default) previews each component's current value inside
its card on the wiring canvas, such as the first rows of a table or a sparkline
of a series; without it a card summarizes the value in one line. It defaults to
the editor's `node_previews`. The button beside the minimap button under the
canvas shows or hides the previews for the current session only, starting from
the setting, so it never marks the dashboard as changed (see
[Previewing a component on the canvas](register-components.md#previewing-a-component-on-the-canvas)).

```python
from panel_flowdash import FlowDash, MemoryAssetStore

editor = FlowDash("my_project", store=MemoryAssetStore())
editor.new_dashboard("Sales")
editor.settings.param.update(refresh_enabled=True, refresh_period=10)  # unsaved changes
editor.save()  # writes the current values with the dashboard
```

### The settings dialog

In edit mode the dashboard bar has a **Settings** button that opens the
**Dashboard settings** dialog; in view mode it is in the bar's overflow menu, and
in a `FlowDashApp` the **Share** button opens the same dialog on its Sharing
section. A list on the left switches between its sections:

- **General**: the dashboard's name, its description, **Header**
  (`header_layout`), **Controls** (`controls_position`), **Preview values on the
  canvas** (`node_previews`), **Frame tiles** and **Show tile titles** (`tile_cards`
  and `tile_titles`), any
  [settings of your own](#add-your-own-settings), **Viewers can run model
  nodes** (`viewers_run_models`), and **Viewers can inspect
  outputs**, which is only offered when the editor has `inspect_outputs` on. Only
  people who may administer the dashboard can rename it; for everyone else, and
  for a standalone `FlowDash`, the name is read-only.
- **Refresh**: **Let viewers refresh this dashboard** (`refresh_enabled`) and,
  while it is on, presets for the refresh period (Off, 1 min, 5 min, 15 min,
  1 hour) and **Custom** for any number of seconds. Below them the dialog says
  when the next automatic refresh runs and how long the last refresh took, once
  it knows.
- **Sharing**, for people who may administer the dashboard in a `FlowDashApp`
  (see [Manage Permissions](manage-permissions.md#restricting-dashboards)). For
  them a **Delete** button sits below the list of sections.

The dialog edits a copy of the settings. **Cancel** discards the changes and
**Save settings** applies them to `editor.settings`. When nothing else on the
dashboard is unsaved, it also saves the dashboard right away, so a setting changed
on its own does not wait for the toolbar's **Save**. When the canvas has unsaved
changes, the settings join them and are saved with the next **Save**; the dialog
says so in its footer. Settings is not offered to people who may only view the
dashboard.

Loading a dashboard applies its stored values. A parameter the dashboard does not
store takes its default, so one dashboard's settings never carry over into the
next. A stored key with no matching parameter is ignored (and logged at debug
level), and saving keeps it, so a dashboard authored with extra settings survives
being opened and saved by an editor that does not know them. A stored value that
the parameter rejects is logged as a warning and replaced by the default.

### Add your own settings

Subclass `DashboardSettings` and hand the class to the editor:

```python
import param
from panel_flowdash import DashboardSettings, AssetStore, FlowDash
from panel_flowdash.app import FlowDashApp


class SalesSettings(DashboardSettings):
    currency = param.Selector(default="EUR", objects=["EUR", "USD", "GBP"])


editor = FlowDash("my_project", settings_class=SalesSettings)
app = FlowDashApp(
    project_dir="my_project",
    store=AssetStore("my_project/assets.db"),
    settings_class=SalesSettings,
)
```

The new parameters appear in the General section of the settings dialog and are
stored with the dashboard.
Values must be JSON serializable, since the stores write them as JSON. For
`flowdash serve`, define the class in the project's `__init__.py` and assign it to
`settings_class` there:

```python
# my_project/__init__.py
settings_class = SalesSettings
```

See [Project configuration](serve-project.md#project-configuration) for the other
options a served project can set this way.

---

## Refresh

`FlowDash.refresh` is a `param.Event`. It fires:

- every `refresh_period` seconds while a dashboard is shown with `refresh_enabled`
  on and the period is above 0,
- when the user clicks **Refresh**, chooses **Refresh now** in edit mode's
  **More actions** menu, picks Refresh in the command palette or presses R, and
- whenever you call `editor.trigger_refresh()`.

`trigger_refresh()` delivers everything the refresh changes as one propagation
pass, so a node fed by two sources that both run again runs once, with both new
values. A bare `editor.param.trigger("refresh")` still fires the event, but each
changed input then reaches its node on its own.

The timer is a single periodic callback per editor. It starts once the page has
loaded, restarts when the period changes, stops at 0, and stops when the dashboard
is unloaded, the editor is disposed or the session ends. In a `FlowDashApp`,
navigating to a page or the launcher unloads the dashboard, and a dashboard whose
load is overtaken by a newer navigation never applies its settings.

Refreshing is something the dashboard's author turns on. With `refresh_enabled`
off, the default for a new dashboard, viewers get no Refresh button, no
auto-refresh menu, no Refresh command in the command palette and no R shortcut,
and the schedule does not run. In edit mode the author can always refresh, from
**Refresh now** in the **More actions** menu, the command palette or R. A
dashboard saved without the setting has it on when it has a `refresh_period`,
so dashboards that refreshed on a schedule keep doing so.

With it on, the dashboard bar in view mode shows a **Refresh** split button whose
tooltip says "Refreshed HH:MM, auto-refresh every 15 min" (the full header layout
also shows it under the title). The button is shown whether or not a period is
set, because a dashboard that does not poll can still be refreshed by hand. Its
menu picks the period (Off, every minute, 5 min, 15 min or hour) for
the current session: it restarts the timer without marking the dashboard as
changed, and is only saved if someone saves the dashboard afterwards.

Next to the dashboard's title an info button shows the `description` setting
and a health chip counts the tiles that are up to date, failed or waiting (see
[Navigation](serve-project.md#navigation)). A tile has failed while one of its
inputs holds a failure carried from upstream (see
[Carry failures downstream](wire-dataflow.md#carry-failures-downstream)), and
waits while a required input is unset.

---

## Use settings and refresh from a component

A component calls `current_dashboard()` while it is being created, in `__init__` for a
`Viewer` or in the function body for a function component. It returns the editor
showing the component, so `settings` and `refresh` are reached without importing
anything from the application. Outside an editor, for example when the component
is rendered on its own, it returns `None`, so a component that must also run
standalone has to check for that.

```python
import pandas as pd
import panel as pn
from panel_flowdash import current_dashboard, register


def load_orders() -> pd.DataFrame:
    ...  # query the database


@register(component=True, page=False, title="Orders")
class app(pn.viewable.Viewer):
    def __init__(self, **params):
        super().__init__(**params)
        refresh = current_dashboard().param.refresh
        self._table = pn.widgets.Tabulator(pn.bind(self._fetch, refresh), disabled=True)

    def _fetch(self, _refresh):
        return load_orders()

    def __panel__(self):
        return self._table
```

The table loads once when the tile is created and again on every refresh. Panel
re-runs `_fetch` because the event is bound to the widget.

Whatever a component subscribes to on the editor or on `settings` while it is
being created is released when its tile is removed, the canvas is cleared or
another dashboard is loaded. The body of an `async` function component counts as
creation too, including the parts that run after an `await`. A subscription added later, for example from a
button handler, is yours to remove with `dashboard.param.unwatch(...)`.

Settings are applied before a dashboard's components are created, so a component
can read `current_dashboard().settings` in `__init__`. Read them again, or bind to
`dashboard.settings.param.<name>`, if the component should follow later changes.

After creation, `current_dashboard()` still finds the editor for the current
session, which is the latest one created in it. Prefer to capture the editor when the
component is created if a page holds more than one.

## Hand resources to components

A host that owns resources components need, such as database connections or data
sources, passes them to the editor as its `context`, a dict keyed by name. Prefix
the keys with your package's name so hosts and libraries do not collide; Lumen, for
example, keeps its source bindings under `"lumen.sources"`. A component reads them
with `dashboard_context()`, which returns a read-only view of the context of the
editor showing it, or an empty one outside an editor:

```python
from panel_flowdash import FlowDash, dashboard_context, register


@register(component=True, page=False, title="Tables", provides=["tables"])
def tables(config):
    source = dashboard_context().get("my_app.source")
    config.tables = source.get_tables() if source is not None else []
    return "Tables"


editor = FlowDash([tables], context={"my_app.source": my_source})
```

`dashboard_context()` works while a component is created and while one of its
outputs runs. Code that runs in threads of its own, such as a thread pool, does not
know which editor it serves, so take the view when the component is created and use
that, or run the code inside `with using_dashboard(editor):`, which makes `editor`
the one `current_dashboard()` and `dashboard_context()` return in the block, e.g. to
call such a helper from a test.

In an app, `FlowDashApp` also tells components who the session is.
`panel_flowdash.auth.session_identity()` returns the signed-in `Identity`, or
`None`, and `session_is_admin()` whether the session administers the project.
Both read the same context, so they work in the same places. To apply a
component's own access rules, pass the admin check along unevaluated, so it only
runs when the rules alone refuse:

```python
from panel_flowdash.auth import evaluate_permission, session_identity, session_is_admin

allowed = evaluate_permission(rule, session_identity(), is_admin=session_is_admin)
```

A check that fails counts as not admin.

The editor copies the dict it is given, and each dict, list or set in it, so one
editor replacing or adding an entry, e.g. `editor.context["lumen.sources"]["s1"] =
source`, does not reach another editor built from the same dict. Other values, such
as the sources themselves, are shared objects. Add to `editor.context` to make more
resources available later; the view a component holds follows such additions, but not
a new dict assigned to `editor.context`. Previews of the assistant run in a separate
editor with a copy of the context, so the components they create find the same
resources. `FlowDashApp` passes `editor_options={"context": ...}` on to the editor of
each session, which gets its own copy.
