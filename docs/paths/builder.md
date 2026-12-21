# Builder Path

You make dashboards and reports for other people, in the browser. You place
components the project offers, wire them into a graph, lay out what viewers
see and save it for them. Writing new components in Python is the
[developer path](developer.md); this one uses the components the
[Wind Energy Explorer](../examples/wind-energy.md) already has, in about ten
minutes.

---

## 1. Open a dashboard in edit mode

On the [running example](index.md), open **Fleet Overview** and press **Edit**
(or <kbd>E</kbd>). **Dataflow** shows the node graph and **Layout** shows
the tile grid. On a wide screen, **Show the dataflow beside** (<kbd>S</kbd>)
shows both. Select a node or tile to open the inspector. Its tabs depend on
what you picked. **Done** returns to view mode.

See [Navigation](../how-to/serve-project.md#navigation) and
[Layout & Sizing](../how-to/layout-and-sizing.md).

## 2. Read the graph

Choose **Dataflow**. Each component on the dashboard is a node with typed
input and output ports, and each edge carries one output into one input.
Click a port to see the value it carries. Values flow along the edges when
they change, so picking a year range reruns every node downstream of the
slider and nothing else.

See [The node graph and data flow](../concepts/dataflow.md) for the model
behind this.

## 3. Add and configure a component

The palette beside the canvas groups the project's components into data
sources, transforms, views and widgets; <kbd>/</kbd> searches it. Find
**Manufacturers** and click it to add a second copy. In **Settings**, set
**Top n** to 5. The tile needs a table before it can show the chart.

See [The component palette](../how-to/register-components.md#the-component-palette)
and [Configure Nodes](../how-to/configure-nodes.md#in-the-editor-and-on-disk).

## 4. Wire it and reshape values on the way

Drag from the `filtered` output of **Filter Turbines** to the `turbines`
input of the new **Manufacturers** node. The editor refuses a connection
whose types don't fit, a second source for the same input and a cycle. To
pick a column, filter rows, sort or aggregate along the way, select the edge
and add **Transform steps** instead of another component.

See [Wire the Dataflow](../how-to/wire-dataflow.md#validation-rules),
[Type compatibility rules](../how-to/define-ports.md#type-compatibility-rules)
and [Transform Edges](../how-to/transform-edges.md#add-a-transform-in-the-editor).

## 5. Let viewers filter

Components marked as controls, such as the year range, sit in a row above the
tiles. In **Layout**, use **Add filter** in that row to filter every view
whose data has the chosen column. Brushing a chart highlights matching rows
on all linked charts and filters tables, KPIs and text to those rows.
Neither needs wiring.

See [Filter Dashboards](../how-to/filter-dashboards.md) and
[Link Selections](../how-to/link-selections.md).

## 6. Lay out the tiles

In **Layout**, drag tiles by their top handles to reorder them. Drag the
lower-right grip to resize a tile. The **Tile** tab sets its frame and title.
Use the dashboard settings to choose the default frame and where controls sit.

See [Arranging tiles](../how-to/layout-and-sizing.md#arranging-tiles) and
[Tile frames](../how-to/layout-and-sizing.md#tile-frames).

## 7. Set how the dashboard behaves

**Settings** in the edit bar holds the description, whether viewers may
refresh the dashboard and how often it refreshes, and what else viewers may do: inspect outputs, which also lets them duplicate and
download the dashboard, and run model nodes.

See [Dashboard Settings and Refresh](../how-to/dashboard-settings.md#the-settings-dialog).

## 8. Let a model read and decide

This step is optional. Configure a model under **Admin** > **AI** first.
A **Model** node, among the views in the palette, summarizes the table, chart
or text wired into it, or answers a closed question about it. Its answer
feeds a text tile or the report, and a **Gate** or **Route** node uses a
decision to hold back what runs behind it. You choose how much of the data
the model sees and cap what a run may cost.

If the project offers tools, a **Tool** node calls an MCP tool or one the
app registers, with its arguments typed in or wired from upstream, and can wait
for your approval before each run.

See [Model Nodes](../how-to/model-nodes.md),
[Tool Nodes](../how-to/tool-nodes.md) and
[Scope and sharing](../concepts/scope-and-sharing.md).

## 9. Write the report

Click **Save**, then **Done**. In **More actions**, choose **Create report
from this dashboard**, then **Create report**. The report opens in edit mode
with its own copy of the graph and a document based on the dashboard's
groups and tiles. Add headings, prose with live `{{ node.port }}` values,
or blocks showing nodes, groups and questions. Save the report before
returning to the dashboard.

See [Report](../how-to/enable-the-agent.md#report),
[the report format](../reference/dashboard-yaml.md#report) and
[Reports](../how-to/persist-dashboards.md#reports).

## 10. Ask for a change

With a [model configured](index.md), return to **Fleet Overview**, choose
**Edit**, open **Ask** and describe the change: "add a table of the ten
largest projects next to the map". Its edits land on your canvas as unsaved
changes, outlined until your next request, and each request can be undone as
a whole. Saving, deleting and sharing always ask you first.

See [What the agent can do](../how-to/enable-the-agent.md#what-the-agent-can-do)
and [The agent and its limits](../concepts/agent.md).

## 11. Save and share

**Save** (<kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>S</kbd>) stores the dashboard;
if someone else saved it meanwhile, you are told rather than overwriting
their work. With history enabled, you can undo saved edits across sessions. On a
[server with sign-in](../how-to/sign-in-and-invite.md), the owner can use
**Share** to give other people or groups view or edit rights.

See [Undo, redo and the edit history](../how-to/persist-dashboards.md#undo-redo-and-the-edit-history),
[Concurrent edits](../how-to/persist-dashboards.md#concurrent-edits) and
[Restricting dashboards](../how-to/manage-permissions.md#restricting-dashboards).

---

## Where to go next

- [Developer path](developer.md), to write the components you place
- [Dashboard YAML Format](../reference/dashboard-yaml.md), to keep dashboards
  as files in version control
- [Assets](../concepts/assets.md) and [Permissions and groups](../concepts/permissions.md)
