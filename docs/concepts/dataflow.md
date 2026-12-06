# The Node Graph and Data Flow

Every dashboard, report and chat is a graph. Its nodes are placed
components, its edges carry values from one node's outputs to another's
inputs, and a value moves along an edge whenever it changes. The tiles
viewers see are just some of the nodes' views; the graph is what decides
what they show.

---

## Components, nodes and ports

A **component** is code: a function or a Panel `Viewer` registered with
`@register`, offered in the palette. A **node** is one placement of a
component on an asset, with its own config and a name. The same component
can be placed many times.

A component declares **ports**. Outputs are what it publishes, such as a
filtered table or a selected state; inputs are what it reads. Every port has
a type, and an edge is only allowed from an output to an input whose type
accepts it, so a number never reaches a table input by accident. Types can
be registered with subtypes, such as `Turbines` as a kind of `DataFrame`.

See [Define Ports](../how-to/define-ports.md) and
[Type compatibility rules](../how-to/define-ports.md#type-compatibility-rules).

## Edges

An input has at most one source, and the graph has no cycles, so every value
has one clear origin. An edge can carry **transform steps** that reshape the
value on the way, such as picking a column, filtering rows or summing,
without another node. An input with no edge keeps the value set in the
editor, or its default.

See [Validation rules](../how-to/wire-dataflow.md#validation-rules) and
[Transform Edges](../how-to/transform-edges.md).

## How values move

When an output changes, the new value travels along its edges and the
nodes that read it run again; nodes that don't depend on it are left alone.
Every edge from an output hands on the same object, without copying it, so
components treat the values they receive as read-only. A node that a change
reaches along two paths runs once per path, the first time with one new and
one old input.

See [Shared values](../how-to/wire-dataflow.md#shared-values) and
[Fan-in and diamonds](../how-to/wire-dataflow.md#fan-in-and-diamonds).

A few states tell viewers where a node stands:

- **Waiting**: a required input has no value yet, so the tile shows what it
  needs instead of an empty view.
- **Pending**: an async output, such as a slow query, is still running; the
  node and everything downstream say "Updating" rather than showing old
  values as current.
- **Failed**: the node or an edge's transform raised. By default the inputs
  downstream keep their last value; with `propagate_failures` the failure
  travels downstream instead, so stale data never looks current, and nodes
  that declare `handles_failures` can show it.
- **Skipped**: a gate held the value back (see below).

See [Required inputs](../how-to/define-ports.md#required-inputs),
[Async outputs](../how-to/register-components.md#async-outputs) and
[Carry failures downstream](../how-to/wire-dataflow.md#carry-failures-downstream).

## Filters, selections and parameters

Three things change what flows without new wiring. **Global filters** filter
every view whose data has the filtered column. A chart's **selection** is an
output like any other, which a filter node reads to narrow other views.
**Parameters** name config fields a dashboard can be run again with, such
as another data source, checked against what the dashboard's components
expect before anything changes.

See [Filter Dashboards](../how-to/filter-dashboards.md),
[Link Selections](../how-to/link-selections.md) and
[Parameters](../reference/dashboard-yaml.md#parameters).

## Model nodes, decisions and gates

A **Model** node is a node whose work is a request to a model. In
*Summarize* mode it reads the table, chart or text wired into it and outputs
text, which a tile or the report shows like any other value. In *Decide*
mode it answers a closed question (yes or no, a choice, a score) about its
inputs as a whole or about each row, and outputs a **decision** with a
probability per option.

**Gates** turn a decision into control flow. A *Gate* passes its value only
while the probability clears its threshold, a *Route* sends the value down
the branch of the option picked, a *Row gate* splits a table into passed,
review and rejected rows, and *Any of* runs on whichever of its inputs is
open. What a closed gate holds back does not run: the nodes behind it keep
their last values and are drawn as skipped, with the gate's reason. A band
below the threshold can hold a decision for an editor to approve or reject,
and a decision that could not be made fails closed unless the gate is set
to fail open.

Model nodes are part of the graph, so their answers are cached and only
asked for again when the inputs change and the node's refresh policy says
so. They count against the same spend limits as the agent.

**Tool** nodes call one MCP or host-registered tool with arguments typed in
or wired from upstream, follow the same cache and refresh policy, and can
wait for approval before each run; see [Tool Nodes](../how-to/tool-nodes.md).

See [Model Nodes](../how-to/model-nodes.md#decisions-and-gates),
[Scope and sharing](scope-and-sharing.md) and
[Spend and audit](spend-and-audit.md).

## The agent's tools

The agent's tools, including the tools of MCP servers, act on the graph
from outside: they add nodes, change config and connect ports, the same
edits a person makes by hand. Each of the agent's tool calls is a step of a
request, recorded in the request's turn, rather than something that runs
again whenever the graph's inputs change. See
[The agent and its limits](agent.md).

## Groups

Groups frame several nodes on the canvas and collapse them into one node
showing the ports that cross the frame. They change only how the graph is
drawn, never how values move, and a report can show a group as one block.

See [Groups](../reference/dashboard-yaml.md#groups).
