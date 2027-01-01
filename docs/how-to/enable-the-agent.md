# Enable the AI Agent

A FlowDash app can come with an AI agent that builds and changes dashboards for the
person using it: "add a map of the filtered turbines", "show the top 10 projects in a
table", "why is the capacity tile empty?". The agent reads dashboards in the
[YAML format](../reference/dashboard-yaml.md), edits the dashboard that is open, and
can do what the command palette offers. It always acts with the rights of the
signed-in user.

---

## Install and choose a model

FlowDash always installs [panel-agents](https://github.com/panel-extensions/panel-agents),
whose components it builds on. The agent also needs the `agent` extra, which adds
[pydantic-ai](https://ai.pydantic.dev), plus the client of the model provider you use:

```bash
pip install "panel-flowdash[agent]" "pydantic-ai-slim[openai]"
```

Set your provider key and model before starting the server. Replace the
example values with your own:

```bash
export OPENAI_API_KEY="your-api-key"
export FLOWDASH_AGENT_MODEL="openai:gpt-6-luna"
flowdash serve my_project/
```

Any model pydantic-ai supports works, written as `<provider>:<model>`. Each provider
needs its client; for [OpenRouter](https://openrouter.ai), for example:

```bash
pip install "panel-flowdash[agent]" "pydantic-ai-slim[openrouter]"
export OPENROUTER_API_KEY="your-api-key"
export FLOWDASH_AGENT_MODEL="openrouter:openai/gpt-6-luna"
```

An admin can also add providers, keys and models in the browser, under Admin, AI
(or the setup wizard's AI step), which writes them to the project file's `ai`
section, see [Project File](../reference/project-file.md#built-in-sections).
Without a model configured, the app runs without an agent. If the extra is missing,
the server logs what to install instead of starting the agent. When a request to the
model fails, for example because the key is wrong or the account is out of credit,
the assistant answers with the provider's error in the chat and the server logs it
with its traceback.

---

## Let people pick the model

Offer several models and a small picker below the assistant's input lets each person
pick the one their next request runs with. List them in `FLOWDASH_AGENT_MODELS`,
comma-separated, each optionally with a label after `=`:

```bash
export FLOWDASH_AGENT_MODELS="openai:<model>=Fast,anthropic:<model>=Thorough"
flowdash serve my_project/
```

or repeat `--agent-model` on the command line (it also takes a comma-separated list),
which overrides the project's `agent_model`, `agent_models` and an `agent` model string:

```bash
flowdash serve my_project/ --agent-model "openai:<model>=Fast" --agent-model "anthropic:<model>"
```

or set `agent_models` in the project's `__init__.py` (or on `FlowDashApp`), where a
model can also carry a description, e.g. a cost hint:

```python
# my_project/__init__.py
agent_model = "openai:<model>"
agent_models = [
    {"id": "openai:<model>", "label": "Fast", "description": "Cheap, good for small edits"},
    {"id": "anthropic:<model>", "label": "Thorough"},
]
```

The default is `agent_model` (or `FLOWDASH_AGENT_MODEL`), which is offered first if it
is not in the list, and otherwise the first model listed. Each id is offered once. With a
single model, whether configured or the model of an `agent` you pass in, the chat
names it in the picker's place, with its full id as a tooltip. An `agent` you pass in keeps running its own
model, and the chat shows the label of a single model listed in `agent_models`, or of
`agent_model` when that is the agent's model. `flowdash serve` refuses to
start when an entry is not a model, naming the entry. A switch applies from the next request and never to one
that is running, each person's pick is their own, and the browser remembers it for
their next visit while that model is still offered. A model whose provider package or
API key is missing is listed disabled, with the reason under its name, and a model's
description shows under its name too; keys are never shown. People who do not get the
assistant (see `agent_authorize`) see no picker. The menus in the assistant's drawer,
the Explore view and Ask tag the project's default model, and give admins a **Manage
models in Admin** entry that opens Admin, AI, so an admin gets the menu even with a
single model. Each request records the model that answered, so the usage line under an
answer and its Details show it.

---

## Configure it in the project

A project's `__init__.py` can set the agent's options by name:

```python
# my_project/__init__.py
agent_model = "anthropic:<model>"
```

`flowdash serve` reads `agent`, `agent_model`, `agent_models`,
`agent_model_settings`, `agent_authorize`, `agent_sensitive_components`,
`agent_approval_rules`, `agent_starters` and `tool_authorize` from it. The
others, such as `agent_factory`, `explore_agent`, `agent_palette`,
`agent_placeholder_hint`, `agent_report_context` and `audit_sink`, are not read
from it: pass them to `FlowDashApp` in an app you serve yourself (the project file's
`general` section turns `agent_palette` and asking in Explore on or off). Each is described
in [FlowDashApp Parameters](../reference/generated/app-parameters.md#agent); the
project file's `permissions` section adds to the approval rules and sensitive
components, see [Project File](../reference/project-file.md#built-in-sections).

To give the default agent knowledge about your project, build it yourself and pass
extra instructions:

```python
# my_project/__init__.py
from panel_flowdash.agent import create_agent

agent = create_agent(
    "anthropic:<model>",
    instructions="Capacities are in MW. Prefer the turbine map for anything spatial.",
)
```

By default the agent's instructions list the components the user may place, with
their ports and config fields, so you do not need to describe those. `create_agent`
also takes pydantic-ai `model_settings`.

An agent added for one narrow job, e.g. answering questions about data with tools of
your own, does not need all the dashboard tools, and every tool and line of
instructions is sent with each request. `create_agent` takes three options for that:

- `tools`: the names of the dashboard tools to offer, e.g. `["set_config",
  "remove_node"]`. It selects tools; approvals and the user's rights apply as before.
- `default_instructions=False`: leave out the instructions about the YAML format and
  how to work on a dashboard. The agent still gets the rules about saving, refusals
  and untrusted text after your own `instructions`, and the rules the tools it is
  offered need: to keep the `# revision:` line of the YAML `get_dashboard` returns
  for `replace_dashboard`, to title with `set_title`, to filter with `add_filter`
  and how to write a report with `edit_report` or `set_report`. Either way the
  instructions of each run name only the dashboard tools that run is offered, and
  the command palette only while the session offers its tools.
- `catalogue`: `"full"` (the default), `"compact"` for component ids and titles only,
  or `"none"`. Without `list_components` and with `"none"` the agent cannot discover
  components. The full catalogue takes up to 13,500 characters; past that it lists
  only ids and titles. To keep a large library under it, give components with a long
  `description` a short `summary` in `@register(summary=...)`: the catalogue lists
  the summary, and `list_components` returns the full description. FlowDash's own
  components take under half of the limit.

For such an agent in the app, also pass `FlowDashApp(agent_palette=False)` to leave
out the command palette tools:

```python
agent = create_agent(
    "anthropic:<model>",
    instructions="You answer questions about the data with the data tools ...",
    toolsets=[my_data_tools],
    tools=["set_config", "remove_node"],
    default_instructions=False,
    catalogue="none",
)
```

Tools of your own that read or change the open dashboard should run the way the
dashboard tools do: refused once the person has switched to another dashboard,
waiting for another request's edits before they change it, recorded as the agent's
edits, and with refusals (`PermissionError`, `NotApplied`) reported to the model
rather than retried. Name them in a `DashboardToolCalls` capability, those that
change the dashboard as `editing`, or wrap each function with
`guarded(func, lock=True, listen=True)` before adding it to a toolset with
`sequential=True`. Either way an editing call runs on its own rather than alongside
the model's other calls of the step, and calls on an Explore answer take turns, so a
failed edit takes back only its own copies. To run your own code this way outside a
tool function, call `run_tool_call(deps, call, run_id=ctx.run_id, ...)`: without
`run_id`, the call belongs to the run the request is already pinned to.

```python
from panel_flowdash.agent import DashboardToolCalls

agent = create_agent(
    "anthropic:<model>",
    toolsets=[my_data_tools],
    capabilities=[DashboardToolCalls(["describe_table"], editing=["add_chart"])],
)
```

An agent passed as `agent=` runs on its own model, so it leaves out the models of
`agent_models` and of the project file's `ai` section. To build your own agents on
those models instead, pass factories. FlowDash calls `agent_factory(model, choice)`
with the pydantic-ai model (or model string) it resolved and the
`panel_agents.ModelChoice` naming it, for the default model when a session starts and
for each other model the person picks, or a spending limit falls back to, the first time
a request runs on it. `explore_agent_factory` does the same for the Explore view, which
otherwise gets the default Explore agent on the same model:

```python
from panel_flowdash.agent import create_agent, create_explore_agent
from panel_flowdash.app import FlowDashApp


def build_assistant(model, choice):
    return create_agent(model, toolsets=[my_data_tools], defer_model_check=True)


def build_explorer(model, choice):
    return create_explore_agent(model, toolsets=[my_data_tools], defer_model_check=True)


FlowDashApp.build_routes(
    "my_project/",
    agent_factory=build_assistant,
    explore_agent_factory=build_explorer,
)
```

Everything else stays FlowDash's: which models each person is offered (`offered_to`
and `groups`), the picker and its labels, spending limits and fallbacks, and a model
changed in Admin, AI applying from the next session. Without a model offered to the
person there is no assistant and the factory is not called. FlowDash's own agents skip
pydantic-ai's model check while there is a choice of models, so that a default without
a key does not keep the others from being picked; `defer_model_check=True` does the same
for yours. With Explore on, FlowDash's own assistant is told to leave questions about the
data to Explore; an agent your factory builds gets only the instructions you give it, so
add your own equivalent if you want that split.

An `agent_factory` that fails when a session starts turns the assistant off for that
session when the models come from the project file, as an unusable model does; with
`agent_model` or `agent_models` the error is raised, as it is for a model given in code.
An `explore_agent_factory` that fails when a session starts turns only asking in Explore
off and leaves the assistant on. A factory that fails for a picked model refuses that
request with the error. A model string given as `agent` names the default model and works
with a factory; passing a factory together with a ready-made agent (or `False`) as `agent`,
or any explicit `explore_agent` with `explore_agent_factory`, raises a `ValueError`.

### Add tools to both agents

To give the agents more tools, such as those of a data library, you don't need a
factory. `agent_toolsets` takes pydantic-ai toolsets taking `FlowDashDeps`, and
FlowDash adds them to every run of the assistant and of the Explore agent, however
those are built: its defaults, a factory's, or one passed as `agent`.
`agent_instructions` adds text to both:

```python
from pydantic_ai import FunctionToolset

from panel_flowdash.agent import AgentTools
from panel_flowdash.app import FlowDashApp

FlowDashApp.build_routes(
    "my_project/",
    agent_toolsets=[
        AgentTools(
            FunctionToolset([describe_cells, add_cell_map]),
            instructions="Use describe_cells before placing a cell map.",
            places={"add_cell_map": "Cells/map"},
        ),
    ],
    agent_instructions="The data is a single-cell atlas.",
)
```

A plain toolset goes to every run of both agents. Each run has a profile: `chat` (a
chat or the Ask home), `explore` (questions about the open dashboard or report),
`dashboard_edit`, `report_edit` and `report_insert` (inserting at one place in a
report). `AgentTools` adds instructions that are given only where the toolset is
offered, `surfaces` naming the profiles to offer it in, e.g. `("dashboard_edit",)`
for a filter control only a dashboard has. Use `("chat", "explore")` for both kinds of
questions. In `places`, name the component each tool places. Calling a tool that places
a sensitive component needs the person's approval, as `add_node` of it does.
A tool may place a sensitive component only if it declares it there: the operations
refuse any other sensitive component it tries to place, or to bring in by replacing
the dashboard's YAML, so an undeclared placement never skips the approval.
The tools act through `ctx.deps.ops`, which in Explore keeps the dashboard and earlier
answers as they are, so a tool must not reach the app or the editor some other way.
A tool of a toolset a factory adds itself can follow the profiles too, with
`prepare=offered_in("dashboard_edit")`, and `ctx.deps.profile` names the run's.
FlowDash's own tools follow `PROFILE_TOOLS`: editing a report offers no tile, filter
bar or new-dashboard tools, inserting into a report only those that write there, and
a dashboard is offered the report tools only while it has a report of its own or
shows it. A toolset with a tool the agent has already, e.g. one a factory adds itself, is left
out for that agent, and of two extension toolsets offering a tool of one name, the
second is left out with a warning. A [component library](register-components.md#components-from-an-installed-library)
can offer its tools the same way with `__flowdash_agent_tools__`.

---

## What the agent can do

Choose **Ask** on Home to start a project chat. On a dashboard or report,
**Ask** shows which asset you're working with. **Explore** answers without changing
it. Switch to **Edit** to make changes, review versions and approve tool calls.
Each asset has its own conversation in this session. Return to an asset to pick
up where you left off.

The command palette (Ctrl+K) also offers **Ask** for whatever you typed.
In full screen, a call waiting for approval shows a notice whose **Review**
button leaves full screen and opens the drawer.
The chat folds each request's steps into one work log line ("Worked for 4.9 s ·
7 steps · …"), which opens to a row per step named in the dashboard's terms
("Connect filter to map", "Change kpi: label"). A step a tool refused or that failed
stays pinned under the line, with the reason and whether a later call of the same tool
on the same node, dashboard or column retried it, and when a request ends with steps
refused or failed and not redone, the agent is told to name them in its answer. Hosts name their own tools'
steps with `panel_flowdash.agent.register_tool_labels({"run_sql": "Query the data"})`,
where a label may also be a callable taking the call's arguments, and describe them
for a chat's work log with `register_step_text` (see
[the chat page](serve-project.md#the-chat-page)). On a phone the
drawer opens over the page instead of beside it. The agent's edits appear on the
user's canvas as they happen, as unsaved changes:
a dashboard shown in view mode switches to edit mode, and Save, Discard and the
unsaved-changes review work as for the user's own edits. The nodes and tiles the
agent added (green) or changed (amber) during a request stay outlined until the next
request or until the user leaves edit mode.

- **Read**: list the components, get the open asset as YAML, validate
  YAML and preview a dashboard without showing it, getting each node's status and
  small samples of its outputs.
- **Edit**: add and remove nodes, change config, connect and disconnect ports, set
  edge transforms, lay out tiles, change settings, or replace the whole dashboard
  with YAML.
- **Drive the page**: run commands within this workspace, such as refreshing or
  switching to view mode. The agent can't use the palette to open another asset.
- **Create a report from a dashboard** or the other way round: review the
  `create_asset` request before leaving. Approval creates and opens the new
  asset, copying the graph and views unless you asked to start blank. Save or
  discard outstanding edits first.
- **Store**: save, delete and share dashboards, each only after the user approves
  the call. The save approval lists what is stored and calls out changes of who can
  see the dashboard's data. If the agent changes the dashboard between asking and
  saving, the save is refused and the agent has to ask again, so what the user
  approved is what is stored. Delete and share approvals name the dashboard's title.
- **Share**: add viewers and editors and take people off the list. A private
  dashboard stays private unless the call sets `everyone`; blocked people stay blocked
  unless the call names them in `unblock`; both show in the approval. Empty names
  and `group:` without a group are refused.

The drawer's artifact view shows the dashboard's
[edit history](persist-dashboards.md#undo-redo-and-the-edit-history): one version for
each request to the agent and one for each burst of the user's own edits. The user can compare
versions, see what changed in the dashboard's terms ("Connected filter.filtered →
map.turbines", "kpi: metric: turbines → capacity"), undo a whole request, and go back
to or forward to any version, with the same rights checks as the editor's own undo. A
restored version's config checks run afterwards, and a warning names the nodes that fail.
The agent cannot undo or redo through the command palette; those commands are the
user's. With `editor_options={"history": False}` each tool call publishes a version
instead, and applying one that predates the user's own edits asks first.

A node the agent added offers **How was this made?** in its tile's More menu in view
mode, and a *History* tab in the sidecar when it is selected while editing. Both show
the request that created the node, in a side sheet in view mode; a sheet still open
when you press Edit hands over to the *History* tab. They show
the question, every model call (model, tokens, the share read from the cache, duration
and failed attempts) and tool call with its arguments and result, and the versions of
the dashboard it published. Below it, "Changed later by 2 requests" counts the later
turns whose summary names the node, with a link to each request whose calls are still
in the session. The same view opens from the **Details** link under each answer in the
chat and from **How was this made?** on a request in the version history. A node knows
its request through its `origin` turn, which names the agent's run.

Model and tool calls are kept in memory for the session that made them. After a reload,
or in another session, the view shows what the dashboard file records instead: the
question, when it was asked and what it changed. Your own requests are always shown in
full. Someone else's are shown without their content (which tools and models ran, with
tokens and timings, but no question, summary, arguments, results, messages or errors)
to people who may only view the dashboard, and to anyone who may not use the component
of a node the request created. Set `editor_options={"provenance": False}` to leave the
action out.

### Start a new dashboard

A new dashboard, blank or from a template, opens in edit mode with Ask on, so the
assistant's drawer is open beside the canvas, on its chat. Above the chat it offers up
to three questions to start from, one click each, until the dashboard's first request,
and they go when you leave edit mode or open another dashboard. By default they ask
about the data sources you may place, by their titles in the component palette, or
the titles of their palette presets: "What's in Wind Turbines?", "Add a table of
State Population". A dashboard from a template is not offered to add a table. Nothing
is loaded to write them, though a new dashboard waits for the palette presets its
components load. Where the drawer would cover the canvas, as on a phone, it stays
closed and the questions wait in it until you choose **Ask** from the More actions
menu. A component added to a new dashboard from the component gallery opens it
without the assistant.

A project that knows its tables better, such as one served by Lumen, passes
`agent_starters`, a callable that takes a read-only `StarterContext` and returns the
questions, or an awaitable of them. The context has the signed-in person's `identity`
(their user name, groups and login claims), the new dashboard's `asset_id` and
`title`, its `origin` (`"blank"` or `"template"`) and `template` id, and the `tables`
the person may place. Returning None offers the default questions and an empty list
none; a hook that fails, returns something other than a list of questions, or, with
the palette presets the dashboard waits for, takes over ten seconds offers none, and
questions that would arrive after you started typing or asking are left out.

```python
# my_project/__init__.py
from panel_flowdash.agent import default_starter_questions

def agent_starters(context):
    if "finance" in context.identity.groups:
        return ["How did revenue change this quarter?", *default_starter_questions(context)]
    return None
```

### Ask and Explore

**Ask** in a dashboard's top bar, next to Edit, opens
the Explore feed left of the dashboard or the report, which stay on screen beside it.
Drag its right edge to resize it, from 320 pixels to half the window; the width is
remembered by the browser, and the feed keeps to half the window as the window narrows.
In edit mode Ask opens the assistant's drawer instead. In **Ask**, choose
**Explore** to ask about the data or **Edit** to change the open dashboard
or report. The label above the conversation tells you which one you are working on.
Edit mode starts with Ask as view mode left it, and Done gives view mode back its own
Ask: the feed comes back if it was open before, whatever happened to the assistant
meanwhile, and opening the assistant in edit mode or from the command palette never
opens the feed later. A phone has no room beside the dashboard,
so there Ask, in the More actions menu, shows the feed in place of the dashboard.

The feed shows the dashboard as a conversation: one entry per turn, the question,
the assistant's steps and answer, and below it a card for each node the turn created,
showing that node live. A view or control shows what its tile shows, except docked
beside the dashboard or the report, where the card says where its tile is; a data source or
transform shows its output as a table. **Add to dashboard** on a card places the node's
tile on the grid, and "On dashboard" says it is there already. A card whose node a later
turn changed says so ("Changed later by 1 manual edit"), and a batch of manual edits is
an entry of its own listing what changed. Nodes made before the dashboard recorded turns
are listed, collapsed, in a first entry, and open one at a time.

The question box at the bottom asks the Explore agent, which is separate from the
assistant in the drawer: Explore is for questions about the data, the drawer for
changing the dashboard. Each keeps its own conversation, so a question asked in one does
not show in the other, while a model picked in either is used by both. With an Explore
agent the feed holds the requests asked in Explore, including those of earlier
sessions; the dashboard's other turns are listed, collapsed, in an "Earlier requests and
edits" entry at the top. Requests made in
this session show every step; after a reload, or for requests made by others, an entry
shows what the dashboard file records, with the same redaction as **How was this
made?**. While the feed is shown the drawer stays closed, and an approval the Explore
agent asks for is answered in the feed. An approval waiting on the surface out of sight
shows a notice whose Review button brings it back, and leaving Explore with an approval
of the drawer's pending opens the drawer on it. People who may only view the dashboard get the feed
without the question box or the option to add answers.

In the feed, on a chat's page and in the drawer, an approval waits in the pending dock
above the composer, so it stays in view while the answer scrolls; what you type in the
composer meanwhile is sent with the decision as the reason, and several waiting
approvals show one at a time, oldest first. In the feed and on a chat's page, the
approval shows the tool (for an MCP tool, its server and name), why the project asks,
and the arguments, with an argument that names one of the chat's answers shown as a
chip. Only the person who asked may decide: they get Deny and Approve in the dock, plus
Edit on the card to adjust the tool's arguments before approving. Anyone else sees the
request and who it waits for, without the buttons; a read-only chat has no composer, so
there it shows in the feed without them. Once decided, the work log lists the step with
the decision, e.g. "Denied by ada: “Wrong channel”".

The Explore agent's answers stay off the dashboard until someone adds them. Each
session builds them in an exploration of the open dashboard: a hidden editor holding
a mirror of each of the dashboard's nodes, whose outputs follow the dashboard node's,
so an answer built on a filtered table follows the dashboard's widgets. The agent can
read the dashboard's nodes and connect its own nodes to them, but cannot change them or
lay out, save or share anything, and an Explore request makes no turn of the dashboard
and no step of its Undo. It may add a data source the host offers as it is, without
config of its own (`ExplorationOps(allow_source=...)` changes the rule), and is told to
build on the dashboard's source when it has one with the same config rather than load
it again. A mirror follows
its dashboard node again when an Undo brings it back. Only the open dashboard's
exploration is kept, with the answers of its latest 20 requests; an older answer keeps
its card, which asks to ask the question again. Each answer of a request (a node it made
that none of its other nodes reads) gets a card, with the nodes it is built from
collapsed under it. Earlier answers stay as they are: a follow-up that changes one of
their nodes changes a copy of it, and of the earlier nodes it is built from, named like
`total_2`, which becomes an answer of its own with its own card
(`ExplorationOps(freeze_answers=False)` lets a follow-up change them in place). A card says when
a dashboard node it is built on changed or was removed since, and keeps showing that
node's last output once it is removed. Answers last as long as the session.

**Add to this dashboard** on an answer's card copies the answer and the nodes it is built from
onto the dashboard, connected to the dashboard nodes it reads. A node the dashboard
already has, with the same component, config and inputs, is reused, and a name the
dashboard uses for another node gets a `_2` suffix. Only the answer's tile is placed on
the grid. The copy is one turn of the Explore request, with its question, and one step of
Undo; the card then says "On dashboard as `name`", and **Show** goes to the dashboard and
marks the tile. When the dashboard shows that answer already, nothing is added and the
card says "Already on dashboard as `name`". A failed addition takes back what it wrote.
On a standalone report the button reads **Add to this report**: the answer's nodes go into the
report's graph the same way, and a block showing the answer is appended to the end of the
report document; the card then says "In report as `name`". The component palette does the
same on a report, so a component added there is shown as a block at the end.

An answer added in view mode is handed to the assistant. Edit mode opens on the Layout
tab with the new tile marked and scrolled into view, and the assistant's drawer opens
beside it with the new node mentioned in its input, as a chip that sending a message
writes as `@name`, so the next instruction is about it. Explore and the assistant keep
their own conversations; the mention is all that passes between them. With the edit
history on, a notice offers **Undo**, which takes the add back in one step and returns to
view mode, where Ask shows the card again, until the dashboard changes again; while an
agent's request runs it waits. Other unsaved changes, such as a second add made
meanwhile, keep the dashboard in edit mode. On a phone, where the drawer covers
the page, the tile stays in sight and the notice's **Ask** opens the drawer. Done
returns to the view the answer was added from.

Only one request at a time edits the dashboard: a request takes it at its first edit and
keeps it until it ends, so each request stays one step of Undo. Adding an answer from
Explore while the assistant's request is editing waits, saying "Waiting for the
assistant's edit to finish", and the assistant waits for an answer being added the same
way. After a few minutes the wait gives up and says so.

`FlowDashApp(explore_agent=...)` chooses the Explore agent. By default it is
`panel_flowdash.agent.create_explore_agent` on the assistant's model: it reads the
dashboard and adds nodes of its own in the exploration, and is told to answer from them.
Pass your own pydantic-ai `Agent` taking `FlowDashDeps` to use it as is (its
`ctx.deps.ops` is an `ExplorationOps`), or `False` to turn asking in Explore off.
Without an Explore agent (or without any agent) Explore shows every recorded turn of the
dashboard, as a record of how it was made.

### Report

Choose **Ask** between blocks to insert text and views at that position. This
request doesn't use the side panel's conversation. From the side panel, new
views go at the end of the report. Data sources stay on the Dataflow canvas.

The agent writes the report, the document the **Report** view shows,
with these tools: `get_report` returns its blocks as YAML, each numbered by its index,
`report_text` returns it as a reader sees it, in Markdown with the `{{ node.port }}`
placeholders filled in, `edit_report` inserts, updates, moves and removes blocks by
index in one call, `set_report` replaces the whole report, `ask_in_report` adds a
question without answering it, and `run_pending` answers such a question in the
current request. A dashboard without a report of its own starts from the one derived
from its groups and tiles. `get_report` starts with a `# revision:` line; `edit_report`
given that token, and `set_report` given YAML keeping the line, refuse the edit if the
report changed since, so a person's edit never shifts the indices under the agent. The
report's text is handed to the model between random markers, as data written by people.
The edits are checked like `replace_dashboard` (blocks must
name nodes, groups and turns the dashboard has), and a new or changed text block whose
placeholder names no node, output, column or row, or reads a value that is not data
such as a view or a whole table, is refused with what to fix, so the agent retries
rather than saving text that shows nothing; text already in the report is not checked
again. The edits need no approval, are one step of Undo per request, and are listed in the
request's summary ("Wrote a paragraph in the report. Added revenue_kpi to the
report."). Each block the agent writes or changes records its turn as `origin`. The
agent is told to put prose about a dashboard in the report, as text blocks with live
placeholders, rather than in text tiles, unless asked for a tile.

A question not run yet shows in the report with a **Run** button. For people who may
edit the dashboard, Run sends the question to the assistant as an ordinary request,
shown in the drawer's chat; the request answers the question's turn, so the nodes it
builds get that turn as their origin and fill the question's block. From the click until
the request ends the button reads "Running" and cannot be pressed again, so a question is
asked once. A request that changes nothing leaves the question waiting. Questions run only in the app. Without
an assistant, or for people who may only view the dashboard, Run is disabled;
`FlowDash(run_pending=...)` takes your own callable, which answers through
`FlowDash.answer_pending(turn_id, run_id)`.

`export_report(format, include_pending)` exports the report as a file the user's
browser saves, as **Export...** in the Report view does: `html`, `pdf`, `docx`, `md` or
`ipynb`. A file leaves the app, so every export waits for the user's approval, and
questions not run yet are never run for it.

After the report, `get_report` gives the agent a catalogue of what placeholders can
read: each node with data outputs (judged by their current values, so an output holding
an object such as a data source is left out) with its values, or a table's row count,
columns, first rows and example placeholders, and each node without data of its own,
such as a chart, with the nearest node upstream that has data. Restricted nodes are
left out, and the catalogue stops at about 6000 characters. A refused placeholder on a
chart suggests that node's data, e.g. `{{ sales.data.region }}`. `edit_report` can
place an inserted block next to the one showing a node, with `"after": "<node>"` or
`"before": "<node>"` in place of `index`, and the reply to an edit shows new text as
readers see it.

Two `FlowDashApp` parameters let a host add what only it knows.
`agent_placeholder_hint` is called with a node's component id and instance and returns
a `panel_flowdash.report.PlaceholderHint(upstream=..., note=...)`: `upstream` names the
input the node's data arrives on, followed first when a node has several, and `note`
is a line for the agent, shown in the catalogue and in refusals. A component can
declare its own with a `__flowdash_placeholder_hint__()` method, which takes
precedence. `agent_report_context` is called with the session's `DashboardOps` and
returns text `get_report` adds after the catalogue, e.g. what the columns mean. Explore
cannot change the report: `edit_report`, `set_report`, `ask_in_report` and
`run_pending` are refused there.

An agent given a subset of the tools (`create_agent(tools=...)`) gets the report tools
by name; `panel_flowdash.agent.REPORT_TOOLS` lists them. When it is offered
`edit_report` or `set_report`, its own instructions are followed by the rule about
where prose goes.

`set_title(title, description)` renames the open dashboard and changes its
description as unsaved changes, stored when the user saves and taken back by undo
like any other edit. Only the dashboard's owner or an administrator may rename it
(`FlowDash(authorize_rename=...)`; without one, only the owner). `add_filter(column, label, widget, value)` adds a column to the dashboard's
[filter bar](filter-dashboards.md), or changes the filter it has, and answers which
views it filters and why the others cannot, e.g. a view whose data has no such column
or a KPI computed from a single number upstream; `remove_filter(column)` takes it out.
A column no view has is refused with the columns there are. `add_filter(scope="local")`,
a control that filters only some views, is refused unless the agent is given a way to
build one with `create_agent(local_filter=...)` or `dashboard_toolset(local_filter=...)`
(the name of its own tool, or a function that builds it). `panel_flowdash.agent.LAYOUT_TOOLS` names
the tools an assistant with its own data tools needs to wire, lay out, title, filter
and report on a dashboard. A global filter on a column a Filter node upstream of a
view already filters on is added with a warning naming those views, since both
apply. When the model calls several tools at once, the tools that change the
dashboard run one at a time and the tools that only read it run in parallel.

Each request to the agent stays on the dashboard that was open when the user sent it:
if the user opens another dashboard while the agent works, every further tool call
and palette command of that request is refused, so the agent stops instead of
changing the dashboard on screen. Only a dashboard the agent opens itself, at the
user's request, becomes the one it works on. When the
agent rewrites a whole dashboard from YAML it read earlier and the user has edited the
dashboard since, the rewrite is refused and the agent reads it again.

---

## Rights

The agent can never do more than the user it works for. Its tools go through the same
checks as the app:

- Components the user may not use are left out of the agent's catalogue and cannot be
  placed. On a dashboard they appear as `flowdash:restricted` stand-ins: the agent
  cannot read or change their config or connections, sees which inputs they feed
  (and cannot connect anything else to those), but can remove such a node, as the
  user can on the canvas.
- Dashboards the user may not open look missing to the agent. On a dashboard the user
  may only view, every edit is refused. Edit rights revoked from another session apply
  to the next edit.
- A viewer's agent only gets the YAML, node details and output samples of a dashboard
  when the dashboard lets viewers inspect its outputs, as for Download and Inspect.
- Deleting and sharing need the same administrator rights as in the app.

---

## Audit log

Every approval decision, every tool call and model call of the agents, and every query
a component reports running on a source go to one append-only log, which admins read
in Admin's **Audit** section. With a project directory it is `.flowdash/audit.jsonl`
in it; [Audit Log](../trust/audit-log.md) lists every kind of entry, what is never
logged and where the log is kept without a project directory.

To send it elsewhere, pass `audit_sink` to `FlowDashApp`: a path, or a callable
receiving each entry as a dict, defined once at module level so every session shares
one log.

A component that queries a source logs it with
`panel_flowdash.audit.record_data_access(source, table, node=...)`; pass names, never
the rows. Work FlowDash runs on its preview threads is logged for its session; from a
thread of your own, pass the session's document as `document=`.

---

## Untrusted text

Dashboard titles, descriptions, config values, column names and data reach the agent
as it works, and other people may have written them, so a dashboard can carry text
that tries to instruct the agent ("prompt injection"). The agent is told to treat all
of it as data, also with `default_instructions=False`, but plan for it to be fooled
sometimes:

- Saving, deleting and sharing always need the user's approval, and the approvals say
  what will happen. Read them before approving.
- Unapproved edits only change the open canvas, which the user sees and can discard.
- Components run as soon as they are placed, with the user's rights. If a component's
  config can reach outside the dashboard (a SQL source, a URL fetch, an expression),
  list it in `agent_sensitive_components`. Then each of these needs the user's
  approval: placing it with a tool or from the command palette; changing the config
  of, removing, or connecting, disconnecting or transforming an edge into one of
  these nodes or a node feeding one, directly or through other nodes; and previewing
  or loading YAML that adds, removes or renames such a node or changes its component,
  config or incoming edges. YAML that leaves every such node as it is on the canvas
  runs without asking, however its values are written. Former ids of a renamed
  component (its `aliases`) count as the component.
- Every web table search needs the user's approval, since its query or URL leaves
  the server, and each request counts toward the project's monthly limit.

---

## Use the tools in your own agent

The operations are plain Python, so they also work without the default agent or
without a page. `DashboardOps` edits through any `FlowDash` editor with that
editor's rights. Run this example from the repository root. Unlike
`flowdash serve`, `FlowDash()` doesn't run the project's `__init__.py`. Importing
[Wind Energy Explorer](../examples/wind-energy.md) registers its `Turbines` and
`StatePopulation` port types and loads the example dashboards into its store.

```python
from panel_flowdash import FlowDash, resolve_identity
from panel_flowdash.agent import DashboardOps

from examples import wind_energy

editor = FlowDash("examples/wind_energy", store=wind_energy.store, user=resolve_identity().user)
ops = DashboardOps(editor)
# Refuses while the editor has unsaved changes, unless discard=True.
ops.open_dashboard("wind-overview")
ops.add_node("Views/kpi", {"metric": "capacity"}, name="total_capacity")
ops.connect("filter.filtered", "total_capacity.turbines")
print(ops.preview()["nodes"]["total_capacity"]["status"])
```

Without a `position`, `add_node` lets the editor place the node by its dataflow and its
tile with the tiles of its kind, see
[Automatic arrangement](layout-and-sizing.md#automatic-arrangement), and
`ops.arrange_canvas()` and `ops.arrange_tiles()` rearrange everything on request;
`ops.arrange_tiles(order=[...], style="stack")` also puts named tiles first or stacks them.
`ops.place_tile(name, width=...)` rebalances the tile's row as dragging its edge does,
and the sizes it sets in a request survive `arrange_tiles` unless you pass
`keep_sizes=False`; `ops.layout_notes` says what it could not apply as asked, and
`ops.describe_layout()` lists the rows with each tile's width. A request a tool cannot
fulfil by being asked again, such as a chart for the top bar, raises `NotApplied`,
which a dashboard tool reports to the model instead of asking it to retry.
Without `name`, `add_node` gives the node a generated name such as `kpi_3fa2c1` and
returns it. A chosen name follows the rules for
[node names](../reference/dashboard-yaml.md#nodes) and is at most 64 characters long,
and a name another node has is refused with a free variant suggested.

Tools of your own can read the dashboard through the same rights: `ops.nodes()` lists
each node's name and component, `ops.node_config(name)` returns a copy of a node's
config, and `ops.node_output("filter.filtered")` the live value of an output,
which must not be changed in place. A node that waits for an input or whose input
failed raises `OutputUnavailable` with its `status`, as `preview` reports it; a
dashboard tool that raises it reports it to the model instead of ending the run.

`dashboard_toolset()` wraps them as a pydantic-ai toolset that runs against
`FlowDashDeps(ops)`. The editor's edit history publishes every edit as a version, so
give your `AgentRunner` the editor's `edit_history.state` to see them in its chat; `dashboard_toolset(["get_dashboard", "set_config"])` offers only
those tools:

```python
from pydantic_ai import Agent

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset

agent = Agent("openai:<model>", deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
result = agent.run_sync("Add a KPI of the total capacity", deps=FlowDashDeps(ops))
```

Run it through a panel-agents `AgentRunner` to have the user approve every save,
delete and sharing change. `approval_policy` takes rules of your own, and with
`sensitive_components` also needs the operations, to resolve component ids:

```python
from panel_agents import RunState
from panel_agents.adapters.pydantic_ai import AgentRunner

from panel_flowdash.agent import approval_policy

deps = FlowDashDeps(ops)
runner = AgentRunner(
    agent,
    RunState(),
    deps=deps,
    approval_policy=approval_policy(sensitive_components=["Sources/sql"], ops=ops),
)
```

Call `deps.start_request()` when the user sends a request and `deps.end_request()`
when it is done, so each request keeps to the dashboard it was sent on.
