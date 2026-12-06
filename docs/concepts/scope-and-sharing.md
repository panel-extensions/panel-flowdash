# Scope and Sharing

Two questions come up whenever a model is involved: which data is a question
about, and how much of that data does the model get to see? FlowDash answers
the first with a chat's **scope** and the second with **sharing levels**.
Neither is the same as sharing a dashboard with people, which is covered in
[Permissions and groups](permissions.md).

---

## Scope: which data a question is about

On the Ask home page and in a chat's composer, the data the host offers
appears as chips: a source's tables, files, metrics. All of it is picked at
first; narrowing it down picks some chips. The picked chips are the chat's
**scope**, stored on the chat (`settings["data_scope"]`) so a follow-up asks
about the same data.

The Explore agent is told the scope, and tools read it as
`ctx.deps.scope`. FlowDash does not keep the agent inside it: a host whose
tools reach the data is the one that enforces it, and can show a notice
under an answer offering to add data to the chat's scope or ask in a new
chat.

See [Ask on the homepage](../how-to/serve-project.md#ask-on-the-homepage) and
[The chat page](../how-to/serve-project.md#the-chat-page).

## Sharing levels: how much a model sees

A **Model** node's *What the model sees* setting decides what of its inputs
is sent with the request:

| Level | A table | A chart | Text | Any other value |
|---|---|---|---|---|
| Aggregates + 20-row sample | Row count, columns and types, aggregates and the first 20 rows | Its spec and its data as a table | In full | In full |
| Schema only | Row count, columns and types | Its spec and its data's schema | In full | Nothing |
| Nothing | Nothing | What kind of chart it is | Nothing | Nothing |

A chart's spec is always sent without its data values. Before a table is
sent, a host can mask it, for example to drop personal data; FlowDash does
no masking of its own. Since the answer is cached by exactly what was sent,
two people whose masking differs never see each other's answers.

The assistant and Explore have no sharing level. They read the dashboard's
YAML, the components on offer and small samples of node outputs (for a
viewer, only when the dashboard lets viewers inspect its outputs), plus
whatever the host's own tools return. Objects such as data sources are
named by their type, never by their repr, and credentials in error messages
and tool results are masked before they reach a model.

See [What is shared](../how-to/model-nodes.md#what-is-shared) and
[Masking data before it is shared](../how-to/model-nodes.md#masking-data-before-it-is-shared).

## Where answers go

A chat is private to its owner. Nothing in it becomes visible to anyone else
except by being copied onto a dashboard or report they can open, and then
it is shared like the rest of that asset. Explore answers on a dashboard
last as long as the session unless someone adds them.

A Model node's answer generated while the dashboard is edited is saved with
it; one generated in view mode, or by a viewer, is shown and cached for the
server process but not saved.
