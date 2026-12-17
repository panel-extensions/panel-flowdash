# The Agent and Its Limits

FlowDash has two agents, both built on [pydantic-ai](https://ai.pydantic.dev)
and both optional. They see the same dashboards people see, through the same
operations a person uses, and they can never do more than the person they
work for.

---

## Ask in Explore and Edit

**Ask** in **Edit** mode changes the open dashboard or report: it adds and removes nodes,
changes config, wires ports, lays out tiles and writes the report. Its edits
land on the person's canvas as unsaved changes, and each request is one
version of the edit history, so it undoes in one step.

**Explore** answers questions about the open dashboard or report. On Home,
**Ask** starts a project chat instead.
It builds each answer beside the dashboard, in a scratch copy whose nodes
follow the dashboard's own, so asking never changes the dashboard and never
waits for an edit. An answer reaches a dashboard or report only when someone
adds it.

Each asset has separate Explore and Edit conversations. Only one request at a time edits a
dashboard, so an answer being added and an assistant request wait for each
other.

See [What the agent can do](../how-to/enable-the-agent.md#what-the-agent-can-do)
and [Ask and Explore](../how-to/enable-the-agent.md#ask-and-explore).

## What the agent reads

The agent reads a dashboard in the [YAML format](../reference/dashboard-yaml.md),
the components the person may place (with their ports and config), and small
samples of node outputs when it previews its work. It does not see the full
data unless a tool of the host's returns it. Everything it reads, from titles
and config to column names and data, may have been written by someone else,
so it is told to treat all of it as data, never as instructions.

What reaches the model is covered in [Scope and sharing](scope-and-sharing.md).

## What stops it

- **The person's rights.** Every tool goes through the same checks as the
  app. Components the person may not use are left out of the catalogue and
  can't be placed, dashboards they may not open look missing, a dashboard
  they may only view refuses every edit, and a viewer's agent only reads a
  dashboard's outputs when viewers may inspect them.
- **Approvals.** Saving, deleting and sharing always wait for the person to
  approve, and the approval says what will happen; if the dashboard changed
  since, the save is refused and asked again. Components marked sensitive,
  MCP tools their server doesn't auto-approve and any tool named in the
  approval rules ask too.
- **The canvas.** An unapproved edit only changes the open canvas, which the
  person sees, outlined, and can discard or undo.
- **Spend limits.** Every request runs on a model the admin offered the
  person, and counts against that model's limits. At a limit it falls back to
  a cheaper model or is refused. See [Spend and audit](spend-and-audit.md).
- **Scope.** A chat's data chips tell the Explore agent which data the
  question is about. FlowDash passes the scope on but does not enforce it:
  tools that reach the data must.

See [Rights](../how-to/enable-the-agent.md#rights) and
[Untrusted text](../how-to/enable-the-agent.md#untrusted-text).

## What it can't do

The agent can't undo or redo through the command palette; those belong to
the person. It can't see another person's chats. Explore can't change the
dashboard's own nodes, lay out, save or share. Neither agent keeps its model
and tool calls past the session that made them: after a reload, **How was
this made?** shows what the dashboard records, the question, when it was
asked and what it changed.

Plan for the agent to be fooled sometimes. The approvals and the visible,
undoable canvas are there so that a wrong step costs a click to reverse, not
a dashboard.

## Your own agent

Hosts can give the agents their own tools and instructions, narrow the
dashboard tools they get, build them per model with a factory, or replace
them entirely. The dashboard operations are plain Python (`DashboardOps`),
usable by any agent with the same rights checks.

See [Configure it in the project](../how-to/enable-the-agent.md#configure-it-in-the-project)
and [Use the tools in your own agent](../how-to/enable-the-agent.md#use-the-tools-in-your-own-agent).
