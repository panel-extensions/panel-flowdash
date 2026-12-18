# See What Uses a Source, Table or Asset

FlowDash works out which dashboards, reports and chats read each data
source and table, place each component and were made from each asset. It
shows this in three places:

- **Admin > Sources** has a **Used by** column counting the dashboards,
  reports and chats that read each source, with their titles on hover.
- An asset's **info** button (the ⓘ beside its title in view mode) lists
  what it reads: its sources and tables, the dashboard it was made from, the
  chats whose answers were added to it and its components, each with the
  nodes using it. Below them it lists what uses the asset.
- Before you **delete or rename** a dashboard or report, or **disconnect** a
  source, the confirmation lists what uses it, with the nodes involved, and
  says what happens to them.

Nothing extra is stored: the lineage is derived from the stored assets the
first time it is needed and kept after that. When an asset is saved,
deleted, renamed or given to a new owner, only that asset is read again.
With several server processes sharing one store, another process's change
shows within a minute.

Chats are private. Their owner sees them by name; everyone else sees only
how many there are. The delete and rename dialogs also only name dashboards
and reports you may open. Anyone who may view a dashboard or report can open
its info, which names the sources, tables and components it reads; the
dashboard itself shows that data already.

## Tell FlowDash what your nodes read

FlowDash has no data model of its own, so by default a node reads the
`source` and `table` strings of its config: a node with
`config={"source": "warehouse", "table": "orders"}` reads the `orders` table
of `warehouse`, and a node with only a `source` reads the whole source. Every
node downstream of it along the edges uses that table too.

When your nodes say what they read some other way, for example in a SQL
query, give `FlowDashApp.lineage_reads` a function that takes an
`AssetModel` and returns what its nodes read, as
`panel_flowdash.lineage.DataRead` objects, `(source, table, node)` tuples or
plain source names:

```python
from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.lineage import DataRead

def lineage_reads(model):
    for item in model.items:
        if item.component_id == "SQLQuery":
            for table in tables_in(item.config["sql"]):
                yield DataRead(item.config["source"], table, item.instance_id)

app = FlowDashApp(project_dir="my_project", store=AssetStore("my_project/assets.db"), lineage_reads=lineage_reads)
```

It replaces the default. It is called once per asset and again only after
that asset is saved, so it may parse queries. If it raises, the asset counts
as reading nothing and the error is logged.

Give every session the same function, so they share one index. A function
made per session (a closure over the app, or one of its methods) works too:
FlowDash holds it weakly and drops its index with the session, but each
session then builds its own.

## Read the lineage from Python

`FlowDashApp.lineage` is the store's `LineageIndex`, shared by every session
that uses the same `lineage_reads`. A host can use it for its own views,
such as a data catalog's "Used by" column, instead of scanning the
dashboards itself:

```python
lineage = app.lineage

lineage.used_by_table("warehouse", "orders")  # Dependents
lineage.used_by_source("warehouse")
lineage.used_by_component("Chart")
lineage.table_usage()                         # {(source, table): [AssetUse, ...]}
for asset in app.store.all_assets():
    lineage.used_by_asset(asset.asset_id)       # reports made from it, chats adding to it
    lineage.reads(asset.asset_id)               # sources, tables, components, ...
```

These read the store the first time and after another process changes it,
so in a server callback call them off the event loop, with
`await asyncio.to_thread(app.lineage.used_by_table, "warehouse", "orders")`.

Each `AssetUse` has the asset's `asset_id`, `title`, `kind`, `owner` and the
names of the `nodes` that use the thing. `Dependents.visible_to(identity,
store=app.store)` splits the uses into those the person may see by name and
a count of the rest.

To show the same "what breaks" list before your own delete or rename, for a
table, say, use the helpers in `panel_flowdash.ui`:

```python
from panel_flowdash.ui import what_breaks_markup, what_breaks_pane

pane = what_breaks_pane()  # put it in your confirmation dialog
uses, hidden = app.lineage.used_by_table("warehouse", "orders").visible_to(
    app.identity, store=app.store
)
markup = what_breaks_markup(uses, hidden, "These dashboards will no longer find it.")
pane.param.update(object=markup, visible=bool(markup))
```

`used_by_icons(uses, hidden)` gives the cell a `DataTable` `icons` column
shows, as in Admin > Sources.
