# Data Handling

This page follows data through FlowDash: who can see it, which parts of it
reach a model provider and when, and where it is stored afterwards. The
concepts behind it are in [Scope and sharing](../concepts/scope-and-sharing.md),
[Permissions and groups](../concepts/permissions.md) and
[Storage](../concepts/storage.md).

---

## Where data comes from

FlowDash ships no database drivers. The data on a dashboard comes from
components your developers register and from data sources the host app
connects (`FlowDashApp.source_registry`, see
[Let Admins Connect Data Sources](../how-to/connect-sources.md)). Those
components run in the server process, with the server's credentials, and
FlowDash passes their outputs from node to node. FlowDash refuses
components a person may not use, but it does not filter rows: whether a
person sees only some rows of a source is up to the component and the host.

## What each role can see

| Role | Sees |
|---|---|
| Viewer | Dashboards and reports their rules let them open, as rendered. Node outputs in the inspector, and Model nodes run, only if the dashboard's settings let viewers. Their own chats. |
| Editor | Everything a viewer sees, plus the dashboard's graph, the config of every node and the outputs of nodes, in the editor and through the assistant. |
| Dashboard owner | What an editor sees, plus who it is shared with. Chats are only ever visible to their owner. |
| Project admin | The admin view: models and keys (each key's source and, for keys of eight or more characters, the last four, never the key), people, components, sources, the audit log, and every asset in the store in Admin, Assets, other people's chats included. An admin can download any asset, a chat included, as YAML without the components they may not use, which is noted in the admin log. |

Components a person may not use show as locked placeholders on a dashboard
shared with them and are left out of what the agents see. A component that
refuses data with a `PermissionError` shows as *Restricted*, without the
message, which could name what was refused; the server log keeps it.

## What reaches a model provider, and when

A request to a model provider happens only when someone asks for one, and
only on a model the admin offered them. Nothing is sent in the background,
and FlowDash has no telemetry.

| Who asks | When | What is sent |
|---|---|---|
| A Model node, Summarize, or Decide about its inputs as a whole | When someone runs it, or when its inputs change and its refresh policy is *On change* or *When shown*. Only editors run it unless the dashboard lets viewers. | The prompt, filled with its inputs at the node's sharing level (below). |
| A Model node, Decide per row | As above. A run over more than *Ask first above* rows (25 by default) not decided before waits for someone to press *Decide N rows*. | Every row of the input table not decided before, each with all its columns and values, after masking. A table over the node's row cap (200 by default) is refused, and so is the run unless the sharing level is *Aggregates + 20-row sample*. |
| The assistant | Each request a person makes in the drawer, in edit mode. | The dashboard in the YAML format, the components the person may place, the conversation, and the results of its tool calls: small samples of node outputs (by default 5 rows, at most 20 rows and 50 columns per output; for a viewer, only when the dashboard lets viewers inspect outputs) and whatever the host's own tools return. |
| Explore (Ask on a dashboard, the Ask home, chats) | Each question. | The same kinds of material as the assistant, read from the dashboard or the chat's scratch copy, plus the chat's scope. |
| A decision provider | A Decide node's run, when the host set `decision_provider`. | The question and one text per item, plus the rows of a per-row run. Where it sends them is up to the host. |
| Admin, AI | An admin testing a provider's key, or listing its models. | The key, to the provider's own models or key endpoint. No data. |

The providers FlowDash knows are OpenAI, Anthropic, OpenRouter, Google,
Groq, Mistral and Ollama (`panel_flowdash.ai.PROVIDERS`); any other
pydantic-ai model can be given in code. Ollama runs on a server you choose,
so with one inside your network no request leaves it.

### Sharing levels

A Model node's *What the model sees* decides what of its inputs is sent
(`panel_flowdash.model_node.frame_text`, `chart_text` and `input_text`):

| Level | A table | A chart | Text | Any other value |
|---|---|---|---|---|
| Aggregates + 20-row sample (the default) | Row count, columns and types, per-column count, unique, top, mean, min, median and max, and the first 20 rows | Its spec without data values, and its data as a table | In full, up to 20,000 characters | Its text, up to 20,000 characters |
| Schema only | Row count, columns and types | Its spec without data values, and its data's schema | In full, up to 20,000 characters | Nothing |
| Nothing | Nothing | What kind of chart it is | Nothing | Nothing |

The prompt itself is always sent. A `{{ data }}` or `{{ data.column }}`
placeholder in it only names the table or column, whose contents follow at
the sharing level; `{{ context }}` is replaced by the text itself, unless
the level is *Nothing* (`panel_flowdash.model_node.fill_prompt`).

Before a table is sent, a host can mask it with `ModelService.mask`, for
example to drop personal columns (see
[Masking data before it is shared](../how-to/model-nodes.md#masking-data-before-it-is-shared)).
`FlowDashApp` sets no mask, so panel-flowdash on its own does no masking;
Lumen sets one. Answers are cached by exactly what was sent, so two people
whose masking differs never share an answer.

### What is kept out of requests

- Objects that are not plain data, such as a data source, are named by their
  type, never by their `repr`, which could hold a connection string.
- Credentials in error messages and tool results are masked before they
  reach a model: a URL's password, `password=` and `token=` values, quoted
  values of secret keys and `Authorization` or `Bearer` values
  (`panel_flowdash.value_text.redact_secrets`).
- A Model node's provider key, an MCP server's token and a source's stored
  secrets are handed to the client that needs them and never put into a
  prompt.

Everything an agent reads, from titles to cell values, may have been
written by someone else, so the agents are told to treat it as data, not as
instructions. That lowers the risk of prompt injection but does not remove
it; the approvals in the [Security model](security-model.md#the-agents)
are what limit its effect.

## Tools and MCP servers

A Tool node, or an agent's tool call, sends its arguments to the tool: a
Python function the host registered, which runs in the server, or a tool of
an MCP server the admin configured, which may be anywhere. A Tool node's
arguments can carry a whole input table (`{{ data }}`), with no sharing
level. MCP tool calls wait for approval unless the server's `auto_approve`
lists the tool, and every call and approval is in the
[audit log](audit-log.md). See [Tool Nodes](../how-to/tool-nodes.md).

## What is stored, and where

| What | Where | Holds data values? | Kept |
|---|---|---|---|
| Dashboards, reports, chats | Asset store, `assets.db` by default | Config, titles, report text, the questions asked of the agents and a summary of each turn. A Model node's last answer, per-row decisions, and a Tool node's result (a table up to 500 rows, text up to 20,000 characters) are stored with the node. | Until deleted |
| Edit history | Asset store | Every version of the asset's YAML | Up to 500 versions, 90 days and about 16 MB per asset by default (`history_limit`, `history_max_days`), oldest versions dropped first; admins can prune it |
| Spend and visits | `.flowdash/usage.json` | Spend per model, month and person; each person's last visit and groups; when each asset was last opened; the admin log | Spend per month indefinitely; the admin log's last 500 entries |
| Audit log | `.flowdash/audit.jsonl`, or your `audit_sink` | Who did what on which asset, tool arguments with credentials masked and long values cut to 300 characters. No tool results and no rows. | Indefinitely, see [Audit log](audit-log.md#retention) |
| Settings, permissions, models, MCP servers, admins | `flowdash.yaml` | Secrets only as `${VARIABLE}` references or encrypted values | Until changed |
| Caches | Server process memory | Model node answers (256), per-row decisions (4,096), Tool node results (128), provider model lists (10 minutes, keyed by a hash of the key) | Until the process stops or the entry is pushed out |
| Live sessions | Server process memory | The open dashboard's outputs, the agent's conversation and Explore answers not added anywhere | Until the session ends |

The agents' conversations are not stored: after a reload, a dashboard shows
the question and what it changed, not the model's messages. An Explore
answer asked on a dashboard lasts as long as the session unless someone
adds it; one asked in a chat is stored with the chat.

A Model node's answer generated while the dashboard is edited is saved with
it. One generated in view mode, or by a viewer, is shown and cached for the
server process, but not saved.

An app without a project directory or project file keeps spend and the
audit log in memory only and writes nothing to the working directory.

### Deleting data

Deleting an asset, by its owner or in Admin, Assets, removes it and its
edit history from the store; a delete in Admin, Assets also drops its
"last opened" entry from `usage.json`. The audit log and the admin log in `usage.json` keep their entries,
which name the asset's id and title, not its contents; spend is kept per
model and person, not per asset. Removing a person's
entries from `usage.json` or `audit.jsonl` is a manual edit of those files
while the server is stopped.

Backups and the files to keep are covered in
[Storage](../concepts/storage.md#backups).
