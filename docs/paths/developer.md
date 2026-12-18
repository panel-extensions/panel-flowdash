# Developer Path

You extend FlowDash in Python: you write the components builders place,
configure the app that serves them, connect it to the host application and
its data, and swap in your own storage or agent. This path follows the code
of the [Wind Energy Explorer](../examples/wind-energy.md), in
`examples/wind_energy` in the [example checkout](index.md). If you have not run a project
yet, start with the [Quickstart](../quickstart.md).

---

## 1. Register a component

A component is a function or a Panel `Viewer` decorated with `@register`. A
module in a section folder of the project (`Views/kpi.py`) exporting `app` is
found by `flowdash serve`; an installed library can offer its components the
same way.

See [Register Components](../how-to/register-components.md#the-register-decorator)
and [Components from an installed library](../how-to/register-components.md#components-from-an-installed-library).

## 2. Give it typed ports

`provides` and `requires`, or a Viewer's parameters and `@param.output`
methods, become the node's output and input ports. Types decide what may be
wired to what; the example registers `Turbines` as a subtype of `DataFrame`,
so a turbine table still feeds any input that takes a DataFrame.

See [Define Ports](../how-to/define-ports.md) and
[Registering your own types](../how-to/define-ports.md#registering-your-own-types).

## 3. Make it configurable

Open `Views/manufacturers.py`. Its `config=["top_n"]` puts the `top_n`
parameter in the inspector's **Settings** tab. Give them
a schema, choices, a code editor or your own editor, and check a config
before it runs.

See [Configure Nodes](../how-to/configure-nodes.md).

## 4. Configure the app

`flowdash serve` runs the project's `__init__.py` and reads its module
attributes as `FlowDashApp` options: the store, the title, dashboard settings,
editor options, the home page and the authorization settings. The example
sets `store`, `settings_class`, `user_groups` and `editor_options` there.
For projects distributed as Python packages, `--package` keeps module names stable.

See [Project configuration](../how-to/serve-project.md#project-configuration),
[Dashboard Settings and Refresh](../how-to/dashboard-settings.md#add-your-own-settings)
and [Serving a package](../how-to/serve-project.md#serving-a-package).

## 5. Embed the editor instead

Without `flowdash serve`, `FlowDash` is a Panel `Viewer` you place in your
own app or notebook, and its methods build, wire and save dashboards from
code, which is also how you test components.

See [Embed the Editor](../how-to/embed-the-editor.md#building-a-dashboard-in-code)
and [Wire the Dataflow](../how-to/wire-dataflow.md).

## 6. Hook into the host

The app calls back into the host for what only the host knows:

- the Ask home page's data chips, suggested questions and "Your data" card
  ([Ask on the homepage](../how-to/serve-project.md#ask-on-the-homepage));
- labels and actions on chat answers, step descriptions and notices
  ([The chat page](../how-to/serve-project.md#the-chat-page));
- rail sections and per-page sidebars
  ([Sidebar sections](../how-to/serve-project.md#sidebar-sections),
  [Page-aware sidebar and contextbar](../how-to/serve-project.md#page-aware-sidebar-and-contextbar));
- node menu entries and provenance chips
  ([Node Actions and Provenance](../how-to/node-actions.md));
- your own section of `flowdash.yaml`, with its admin tab and wizard step
  ([Add a Project File Section](../how-to/project-sections.md)).

## 7. Give the agent your tools

`create_agent` and `create_explore_agent` take your toolsets and
instructions, `agent_factory` builds them on the models the admin offers,
and `DashboardOps` exposes the dashboard operations to an agent of your own,
always with the rights of the person it works for. MCP servers configured in
the project file's `mcp` section add their tools behind the same approvals.

See [Configure it in the project](../how-to/enable-the-agent.md#configure-it-in-the-project),
[Use the tools in your own agent](../how-to/enable-the-agent.md#use-the-tools-in-your-own-agent)
and the [`mcp` module](../reference/api/mcp.md). A Python function you
register as a tool can also be placed on the graph as a Tool node; see
[Registering Python tools](../how-to/tool-nodes.md#registering-python-tools).

## 8. Bring your own store

Dashboards, chats and reports go through a `BaseAssetStore`. The SQLite,
JSON folder and in-memory stores cover one host; a store of your own must
keep each asset's `kind`, check its `revision` on save and keep its edit
history.

See [Persist Dashboards](../how-to/persist-dashboards.md#crud-operations),
[Concurrent edits](../how-to/persist-dashboards.md#concurrent-edits) and
[Storage](../concepts/storage.md).

---

## Where to go next

- [The node graph and data flow](../concepts/dataflow.md), for how values move
  between your components
- [API reference](../reference/panel_flowdash.md)
- [Multi-step Pipeline](../examples/pipeline.md) and
  [Viewer Components](../examples/viewer-components.md), two smaller examples
