# Builder Path

You make dashboards and reports for other people, in the browser. You place
components the project offers, wire them into a graph, lay out what viewers
see and save it for them. Writing new components in Python is the
[developer path](developer.md); this one uses the components the
[Wind Energy Explorer](../examples/wind-energy.md) already has, in about ten
minutes.

---

## 1. Open a dashboard in edit mode

Open **Fleet Overview** and press **Edit** (or <kbd>E</kbd>). The top bar
gains three tabs: **Dataflow**, the node graph; **Layout**, the tile grid
viewers see; and **Split**, both side by side. Selecting a node or a tile
opens the sidecar with its Settings, Spec, Data, Tile and History tabs.
**Done** returns to view mode, which is also the preview.

See [Navigation](../how-to/serve-project.md#navigation) and
[Layout & Sizing](../how-to/layout-and-sizing.md).

## 2. Read the graph

On the Dataflow tab each component on the dashboard is a node with typed
input and output ports, and each edge carries one output into one input.
Click a port to see the value it carries. Values flow along the edges when
they change, so picking a year range reruns every node downstream of the
slider and nothing else.

See [The node graph and data flow](../concepts/dataflow.md) for the model
behind this.

## 3. Add and configure a component

The palette beside the canvas groups the project's components into data
sources, transforms, views and widgets; <kbd>/</kbd> searches it. Drop
*Manufacturers* onto the canvas and set its options in the sidecar's
Settings tab. A component whose spec is code, SQL or a dict is edited in its
Spec tab.

See [The component palette](../how-to/register-components.md#the-component-palette)
and [Configure Nodes](../how-to/configure-nodes.md#in-the-editor-and-on-disk).

## 4. Wire it and reshape values on the way

Drag from an output port to an input port. The editor refuses a connection
whose types don't fit, a second source for the same input and a cycle. To
pick a column, filter rows, sort or aggregate along the way, select the edge
and add **Transform steps** instead of another component.

See [Wire the Dataflow](../how-to/wire-dataflow.md#validation-rules),
[Type compatibility rules](../how-to/define-ports.md#type-compatibility-rules)
and [Transform Edges](../how-to/transform-edges.md#add-a-transform-in-the-editor).

## 5. Let viewers filter

Components marked as controls, such as the year range, sit in a row above the
tiles. **Add filter** in that row adds a global filter on a column, which
filters every view whose data has it without any wiring. A chart that outputs
a selection can drive the other views through a filter node.

See [Filter Dashboards](../how-to/filter-dashboards.md) and
[Link Selections](../how-to/link-selections.md).

## 6. Lay out the tiles

On the Layout tab, drag tiles to reorder them and drag their edges to resize
them. Each tile's Tile tab sets its frame and title, and the dashboard's
settings choose whether tiles are framed at all and how the controls sit.

See [Arranging tiles](../how-to/layout-and-sizing.md#arranging-tiles) and
[Tile frames](../how-to/layout-and-sizing.md#tile-frames).

## 7. Set how the dashboard behaves

**Settings** in the edit bar holds the description, the refresh period and
what viewers may do: inspect outputs, which also lets them duplicate and
download the dashboard, and run model nodes.

See [Dashboard Settings and Refresh](../how-to/dashboard-settings.md#the-settings-dialog).

## 8. Let a model read and decide

A **Model** node, among the views in the palette, summarizes the table, chart
or text wired into it, or answers a closed question about it. Its answer
feeds a text tile or the report, and a **Gate** or **Route** node uses a
decision to hold back what runs behind it. You choose how much of the data
the model sees and cap what a run may cost.

A **Tool** node calls one tool of the project's MCP servers or one the app
registers, with its arguments typed in or wired from upstream, and can wait
for your approval before each run.

See [Model Nodes](../how-to/model-nodes.md),
[Tool Nodes](../how-to/tool-nodes.md) and
[Scope and sharing](../concepts/scope-and-sharing.md).

## 9. Write the report

The **Report** view reads the dashboard as a document, derived from its
groups and tiles until someone writes one. In edit mode, **Customize** it and
write in place: headings, prose with live `{{ node.port }}` values, and
blocks showing nodes, groups and questions, each change one undoable edit.
**Make a standalone report** turns it into a report of its own.

See [Report](../how-to/enable-the-agent.md#report),
[the report format](../reference/dashboard-yaml.md#report) and
[Reports](../how-to/persist-dashboards.md#reports).

## 10. Ask the assistant to do it for you

**Ask** in edit mode opens the assistant's drawer: "add a table of the ten
largest projects next to the map". Its edits land on your canvas as unsaved
changes, outlined until your next request, and each request can be undone as
a whole. Saving, deleting and sharing always ask you first.

See [What the agent can do](../how-to/enable-the-agent.md#what-the-agent-can-do)
and [The agent and its limits](../concepts/agent.md).

## 11. Save and share

**Save** (<kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>S</kbd>) stores the dashboard;
if someone else saved it meanwhile, you are told rather than overwriting
their work. Every edit is a version you can undo, across sessions. **Share**
gives people or groups view or edit rights.

See [Undo, redo and the edit history](../how-to/persist-dashboards.md#undo-redo-and-the-edit-history),
[Concurrent edits](../how-to/persist-dashboards.md#concurrent-edits) and
[Restricting dashboards](../how-to/manage-permissions.md#restricting-dashboards).

---

## Where to go next

- [Developer path](developer.md), to write the components you place
- [Dashboard YAML Format](../reference/dashboard-yaml.md), to keep dashboards
  as files in version control
- [Assets](../concepts/assets.md) and [Permissions and groups](../concepts/permissions.md)
