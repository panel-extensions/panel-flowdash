# Tool Nodes

A **Tool** node calls one tool and publishes what it returns. The tool is
either a tool of one of the project's MCP servers, such as a Slack server's
`post_message` or a ChEMBL lookup, or a Python function the app registers,
such as a clustering step a host library provides. Its arguments are typed
into the node's settings or wired to its inputs, so the call reruns with the
data upstream of it, like any other node.

A call with side effects can wait for a person's approval on the node, and
every call, approval and denial goes to the audit log. The result is stored
with the dashboard and only fetched again when the node's refresh policy says
so, as for a [Model node](model-nodes.md).

---

## Adding a Tool node

The node is built in: find **Tool** in the component palette. It has three
optional inputs and four outputs:

| Port | Kind | What it carries |
|------|------|-----------------|
| `data` (Table) | input, `DataFrame` | A table an argument can take. |
| `context` (Text) | input, `str` | Text an argument can take. |
| `value` (Value) | input | Any value an argument can take. |
| `table` (Table) | output, `DataFrame` | The result, when it is a table. |
| `text` (Text) | output, `str` | The result as text: itself if it is text, otherwise as JSON. |
| `figure` (Figure) | output | The result, when it is a figure or an image. |
| `result` (Result) | output | The result as the tool returned it. |

Pick the tool in the inspector's **Tool** field. It lists the tools you may
use: those the app registers and those of the MCP servers configured for the
assistant (see [Enable the AI Agent](enable-the-agent.md)), named
`server · tool`. The node connects to an MCP server the way the assistant
does, with the same access rules, credentials and `stdio` policy, and opens a
connection for each call. A server whose `offered_to` leaves out `nodes` is
not offered to Tool nodes (by default it lists `assistant`, `explore` and
`nodes`).

---

## Arguments

Once a tool is picked, **Arguments** shows one field per argument of the
tool's schema, required ones marked with `*`. Each has a **Source**: typed in,
or wired to one of the node's inputs. A wired argument shows where its value
comes from instead of a field.

In the node's spec (and in YAML) a wired argument is a placeholder:

| Placeholder | The argument gets |
|-------------|-------------------|
| `{{ data }}` | The table on `data`. A Python tool gets the DataFrame; an MCP tool gets its rows as a list of records. |
| `{{ data.gene }}` | The `gene` column of that table, as a list. |
| `{{ context }}` | The text on `context`. |
| `{{ value }}`, `{{ value.key }}` | The value on `value`, or its `key`. |

A placeholder inside longer text is replaced by the input as text, e.g.
`"Shortlist for {{ context }}"`. Arguments the schema gives a default for and
you leave empty take that default, so the approval card and the audit log
show the full call.

```yaml
nodes:
  post_shortlist:
    component: Tools/Tool
    config:
      tool: mcp_slack__post_message
      arguments:
        channel: "#luad-targets"
        text: "{{ context }}"
```

---

## Approval

A call waits for approval when any of these ask for it:

- the tool is an MCP tool its server's `auto_approve` does not list;
- the call matches one of the app's approval rules, `FlowDashApp.agent_approval_rules`
  or the project file's `permissions.approval_rules` (a rule's `when` sees the
  call's arguments, as for the assistant);
- the tool was registered with `approval=True`;
- the node's **Ask for approval** is set to **Every run**.

While it waits, the node shows the approval card with the tool and its
arguments. **Approve and run** runs this call; **Deny** asks for a reason and
cancels it, and the node shows who denied it and why. **Approve for me on
this dashboard** runs it and approves your later calls of this tool on this
node, until someone clicks **Revoke approval** on the node (a node set to
**Every run** or an approval rule naming `approvers` still asks each time, and
offers no standing approval). The approval is yours alone: anyone else who
runs the node is asked, since the tool runs with their account and
credentials. Only a signed-in person can give one. It also lapses once
someone changes the node's tool, arguments or **Refresh**, or connects one of
its inputs to another node (or the same node through other steps); new
values arriving along the approved connections do not change it, so approve
for the dashboard only when you trust the nodes upstream and the people who
edit them. The dashboard keeps the approval, but it counts only while the
audit log holds the matching approval of that call on that node of that
dashboard, not revoked since: one written into the spec by hand or by the
agent, or copied to another dashboard, asks again. If an approval rule names
`approvers`, only they can decide; others see the card with its buttons
disabled. Only
people who may edit the dashboard run Tool nodes: viewers see the stored
result.

Every call is logged as a `tool_call` entry (the tool, its arguments, success,
failure or denial, and how long it took), and every decision as an `approval`
entry (approved, denied or revoked, by whom, with the reason, and whether it
was a standing approval). The node lists its latest entries under its result.

---

## Results, caching and refresh

The result is published by kind: a table on `table`, text on `text`, a
figure or image on `figure`, and always on `result`. Text or plain data
picked as **Figure** is shown as text, never as markup. **Result** in the
settings picks the kind when the tool's own answer isn't what you want, e.g.
to read a list of records as a table.

As for a Model node, the result is cached by the tool and its arguments, and
by the project and the person who called it, so one person's result is never
reused for another. Calls are told apart by a hash of their pickled
arguments, so a result is only shared for inputs the tool can't tell apart.
A tool taking `ctx`, and an MCP tool or one registered with
`register_tool(..., per_user=True)` when nobody is signed in, is never
served a result another session cached; nor is a call with an input whose
pickle can't be trusted: a lazy query, a function, arguments over 256 MB, or
an object whose class isn't one of Python's built-in, date and collection
types or from NumPy, pandas, Polars or PyArrow (a subclass, say). Such a
call runs rather than share a result. It is also
stored with the dashboard (a table up to 500 rows and text up to 20,000
characters; a larger result is kept for the session only). When an input
changes, **Refresh** decides what happens: **Manual** keeps the result,
marked stale, with **Run again**; **On change** calls the tool again once the
inputs settle; **When shown** does so only while the node's tile is on screen.
Going back to inputs seen before reuses the cached result without a call.
**Run again** always calls the tool.

**Time cap per run (s)** stops a call that takes longer (empty: the MCP
server's own timeout). A failed call, a refused one and the time cap show
their reason on the node, in red.

A node behind a closed gate is skipped like any other node (see
[Decisions and gates](model-nodes.md#decisions-and-gates)), so a cheap decision
can stand in front of an expensive or sensitive call.

---

## Registering Python tools

A host library registers its own tools with `register_tool`, at import time.
They are offered in every session of the process:

```python
import pandas as pd
from panel_flowdash.tool_node import register_tool


@register_tool(result="table", title="Leiden clusters")
def leiden(data: pd.DataFrame, resolution: float = 1.0) -> pd.DataFrame:
    """Cluster the rows of a table with the Leiden algorithm."""
    ...
```

The arguments' schema is read from the signature (pass `schema=` to give your
own), and the description from the docstring's first paragraph. An argument
annotated with a type JSON can't describe, such as a DataFrame, is shown as
one to wire to an input. `result` declares the kind (`"table"`, `"text"`,
`"figure"`, `"json"`, or `"auto"` to tell from the value), and
`approval=True` makes every call wait for approval. A sync function runs on a
worker thread, an async one on the event loop.

A tool that calls models takes a `ctx` argument and reports each call with
`ctx.record_model_call(model, usage, cost)`. The calls are counted in the
app's usage ledger and audit log, and the run stops once they pass the node's
**Cost cap per run ($)**:

```python
@register_tool(result="text")
async def explain(data: pd.DataFrame, ctx) -> str:
    result = await agent.run(...)
    ctx.record_model_call("openai:gpt-6-luna", result.usage(), cost)
    return result.output
```

`FlowDashApp`'s `tool_authorize` hook decides who may use each tool, host
tools included, as it does for the assistant.

An embedder of the editor alone gives it the tools through its context, with a
`ToolService` of their own:

```python
from panel_flowdash import FlowDash
from panel_flowdash.tool_node import CONTEXT_KEY, ToolService

editor = FlowDash(components, context={CONTEXT_KEY: ToolService(user="ana")})
```
