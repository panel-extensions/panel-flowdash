# How-to Guides

The how-to guides hold the steps for one task each. They are grouped by the
four [learning paths](../paths/index.md); each group names the concept pages
that explain the ideas behind its steps. Exhaustive lists of parameters,
project-file keys, hooks and CLI options live in the reference:
[FlowDashApp Parameters](../reference/generated/app-parameters.md),
[Built-in Components](../reference/generated/components.md),
[`register`](../reference/generated/register.md),
[Host Hooks](../reference/generated/hooks.md), the
[Command Line](../reference/generated/cli.md) and the
[Project File](../reference/project-file.md).

## Use Dashboards

For the [analyst path](../paths/analyst.md). Background:
[Assets](../concepts/assets.md) and
[Scope and sharing](../concepts/scope-and-sharing.md).

- [Ask on the homepage](serve-project.md#ask-on-the-homepage), keep the
  answers in [chats](serve-project.md#the-chat-page) and
  [add them to dashboards and reports](serve-project.md#from-a-chat-to-dashboards-and-reports)
- [Find your way around](serve-project.md#navigation): the rail, search and
  shortcuts
- [Ask and Explore](enable-the-agent.md#ask-and-explore) on a dashboard
- [Comment on Dashboards, Reports and Answers](comments.md): threads,
  mentions and resolving
- [Move or Copy Nodes to Another Dashboard or Report](move-nodes.md): split
  a dashboard or send part of it elsewhere

## Build Dashboards

For the [builder path](../paths/builder.md). Background:
[The node graph and data flow](../concepts/dataflow.md).

- [Wire the Dataflow](wire-dataflow.md): connecting components, and what
  happens when a node fails
- [Transform Edges](transform-edges.md): reshaping a value along a
  connection, and adding your own steps
- [Filter Dashboards](filter-dashboards.md): global filters and filter nodes
- [Link Selections](link-selections.md): a selection on one chart driving
  the others
- [Layout & Sizing](layout-and-sizing.md): the tile grid, the sidebar and
  layouts per screen size
- [Dashboard Settings and Refresh](dashboard-settings.md): dashboard-wide
  settings and the shared refresh signal
- [Import Web Tables](web-tables.md): find a table, save its rows and review a refresh
- [Model Nodes](model-nodes.md): summaries, decisions and gates
- [Tool Nodes](tool-nodes.md): calling MCP and registered Python tools, with
  approval per run

## Run a Project

For the [admin path](../paths/admin.md). Background:
[The agent and its limits](../concepts/agent.md),
[Permissions and groups](../concepts/permissions.md),
[Spend and audit](../concepts/spend-and-audit.md),
[Storage](../concepts/storage.md) and the [Trust](../trust/index.md) pages.

- [Serve a Project](serve-project.md): the `flowdash serve` command, the
  project's `__init__.py`, the admin view and the homepage
- [Enable the AI Agent](enable-the-agent.md): models, the assistant, Explore,
  rights and the audit log
- [Connect an OAuth MCP Server](connect-oauth-mcp.md): per-user OAuth 2.1,
  CIMD hosting and a Kilo Pages example
- [Sign In with Google and Invite People](sign-in-and-invite.md): the OAuth
  client, the first admin, the access mode and Admin › Users
- [Manage Permissions](manage-permissions.md): sign-in, groups, sharing and
  who may administer a dashboard
- [Use Your Identity Provider's Groups](identity-provider-groups.md): mapping
  Okta and Microsoft Entra ID groups, Entra overage lookups and SAML routes
- [Let Admins Connect Data Sources](connect-sources.md): the Sources section
  of the admin view
- [Deploy for Many Users](deploy-for-many-users.md): processes, sticky
  sessions, shared state and load testing
- [Promote a Project from Dev to Prod](promote-a-project.md): exporting a
  project to one archive and importing it into another environment
- [Upgrade panel-flowdash](upgrade.md): what each release asks of an
  upgrade, and how to skip several pre-releases at once
- [See What Uses a Source, Table or Asset](lineage.md): the Used by
  column, an asset's info button and the confirmations before deleting
- [Review Feedback on Answers](answer-feedback.md): rating answers in a
  chat, and reviewing and exporting the ratings in Admin, Feedback
- [Schedule Reports and Alerts](schedule-reports.md): email and webhook
  deliveries on a schedule, KPI alerts and the delivery history

## Extend FlowDash

For the [developer path](../paths/developer.md). Background:
[The node graph and data flow](../concepts/dataflow.md) and
[Storage](../concepts/storage.md).

- [Register Components](register-components.md): the `@register` decorator,
  Viewer classes and component hooks
- [Define Ports](define-ports.md): typed inputs and outputs
- [Configure Nodes](configure-nodes.md): design-time configuration and
  custom editors
- [Node Actions and Provenance](node-actions.md): node menu entries and
  where a node's numbers come from
- [Add a Project File Section](project-sections.md): your own section of
  `flowdash.yaml`
- [Persist Dashboards](persist-dashboards.md): the asset stores, and writing
  your own
- [Embed the Editor](embed-the-editor.md): `FlowDash` in your own app,
  without the routing
