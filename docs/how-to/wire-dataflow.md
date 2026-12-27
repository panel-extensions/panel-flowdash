# Wire the Dataflow

The `DataflowGraph` engine manages node instances and edge connections. It
validates connections at wire-time (types, cycles, single-source) and catches
runtime errors via `param.watch`.

In the editor you build this graph visually: each component becomes a node whose
ports are the handles on its left (inputs) and right (outputs), and dragging
between handles creates an edge. In the [wind example](../examples/wind-energy.md), **Filter Turbines**
receives a table and a year range. Its `filtered` output feeds several
views, including the selected **Manufacturers** chart.

![Components wired together on the flow canvas](../assets/images/wiring-canvas.png)

---

## Create a graph

Run this from the directory containing the [quickstart](../quickstart.md)
project. The graph uses the port declarations, so you can test the wiring
without rendering the components.

```python
from pathlib import Path

from panel_flowdash import DataflowGraph, build_component_specs
from panel_flowdash.registry import build_registry

registry = build_registry(Path("my_project"))
specs = build_component_specs(registry)
graph = DataflowGraph(specs)
```

The `on_error` callback is invoked whenever a runtime value propagation fails:

```python
def handle_error(source_id, source_port, target_id, target_port, exception):
    import panel as pn
    pn.state.notifications.error(
        f"Error: {source_port} -> {target_port}: {exception}"
    )

graph = DataflowGraph(specs, on_error=handle_error)
```

---

## Add nodes

Each node is an instance of a component. The instance ID is unique on the
dashboard; the component ID references the spec:

```python
graph.add_node("selector_1", "Analytics/selector")
graph.add_node("chart_1", "Analytics/chart")
```

This creates a `NodeState` parameterized instance with one param per port.

---

## Connect edges

```python
result = graph.add_edge("selector_1", "company", "chart_1", "company")
assert result is True
graph.get_state("selector_1").company = "Globex"
assert graph.get_state("chart_1").company == "Globex"
```

`add_edge` returns `True` on success, or an error message string on failure.
Use this for user-facing notifications:

```python
if result is not True:
    print(f"Cannot connect: {result}")
```

---

## Validation rules

The engine enforces these rules before creating a connection:

### Node and port existence

Both source and target nodes must exist, and the named ports must be present
on their respective node states.

### Single source per input

Each input port accepts at most one incoming connection. Attempting a second
connection returns:

> Input 'company' already has a connection. Disconnect it first.

### Cycle detection

The engine uses BFS to verify that adding the edge would not create a cycle.
Self-loops are rejected immediately.

### Type compatibility

If both the source output and target input have declared types, the output's
type must be the input's type, under any of its spellings (`String` and `str`
are one type), or a subtype of it (`Integer` feeds `Number`). Untyped ports
accept any connection. See
[Type compatibility rules](define-ports.md#type-compatibility-rules).

---

## Runtime validation

After an edge is wired, value changes propagate via `param.watch`. If the
target raises an exception on assignment (e.g. a param validation error), the
`on_error` callback receives the exception. To check for these errors in a
test, record the arguments passed to the callback:

```python
errors = []
checked_graph = DataflowGraph(specs, on_error=lambda *args: errors.append(args))
```

### Shared values

An edge hands its target the very object the source produced, without copying
it, and every other edge from that output receives the same object. Treat the
values arriving on inputs as read-only: a component that edits a DataFrame in
place, e.g. `df["a"] = 0`, changes it for the source and all of its siblings
without any of them being notified. Copy the value first (`df = df.copy()`) if
a component needs to modify it. Transform steps never return their input or a
view of it, so the value of an edge with a transform is the target's own.

### Long chains

Values propagate synchronously, one nested call per node, so a long enough
chain of nodes would exhaust Python's recursion limit. When an update reaches
half of that limit and an event loop is running, as it is in a Panel server
or a notebook, the rest of the chain updates from the next tick of the loop.
Without an event loop the update instead stops shortly before the limit and
`on_error` receives a `RecursionError` for the input it stopped at.

### Fan-in and diamonds

A node is updated once for every path a change reaches it through. When `a`
feeds both `b` and `c`, which both feed `d`, a change to `a` updates `d` twice,
first with the new value from `b` and the old one from `c`, then with both new
values. Likewise a list input fed by N edges from one upstream node is
recomputed N times. Components that are expensive to recompute or that reject
mixed old and new inputs should be placed with this in mind.

To wire many edges at once, e.g. when restoring a saved graph, wrap the calls in
`graph.batch()`. List inputs are then bound once at the end of the block instead
of once per edge. For example, given a list of source IDs and a summary node
with a multi-value `items` input:

```python
with graph.batch():
    for source_id in sources:
        graph.add_edge(source_id, "value", "summary", "items")
```

---

## Carry failures downstream

By default an output that raises, or an edge transform that fails, is logged and
skipped. The connected input keeps its last value, so a downstream component
goes on showing data computed from a value that no longer holds, with nothing to
say so. For dashboards where stale data is worse than no data, switch on failure
propagation:

```python
from panel_flowdash import AssetStore, FlowDash
from panel_flowdash.app import FlowDashApp

editor = FlowDash("my_project", propagate_failures=True)
app = FlowDashApp(
    project_dir="my_project",
    store=AssetStore("my_project/assets.db"),
    propagate_failures=True,
)
```

`DataflowGraph(specs, propagate_failures=True)` does the same for the engine on
its own. For a project served with `flowdash serve`, set `propagate_failures = True`
in its `__init__.py` (see
[`propagate_failures`](../reference/generated/app-parameters.md#propagate_failures)).
The setting is read when the editor or graph is constructed. The failure is still
logged once, where it happens, and the next successful value replaces it.

A failure travels as a [`param.ReactiveError`](https://param.holoviz.org/user_guide/Reactive_Expressions.html)
value, Param's own channel for this, carrying the original exception. What an
input does with it depends on whether the component declared that it handles
failures.

### Inputs that do not handle failures

This is the default. The input keeps its last valid value, so a typed parameter
such as `param.String` is never handed an object it would reject. The failure is
recorded on the node, see `graph.get_failures(node_id).failed`, which maps the
input name to an `InputFailure` with the upstream `source_id`, `source_port`
and the `error`.

In the dashboard, in view and in edit mode, the component's stale content is
faded behind a message saying that the tile could not update and which upstream
component stopped it, and the tile's actions show a Failed chip. A Details
disclosure holds the technical explanation naming the input, the upstream port
and the exception, for example:

> Input 'ticker' is stale: 'inverse' of 'Inverse' failed (ZeroDivisionError: division by zero)

The message disappears when a valid value arrives. If the input is a required one
that has not received a value yet, the message covers the "This tile needs ..."
placeholder, since the failure is why the input is still unset. On the wiring
canvas the node and the failed edge are outlined in red, and the value popup of
the input shows the failure instead of the stale value.

A node with a failed input passes the failure on through all of its outputs for
as long as it lasts, because an output is derived from the inputs and cannot be
trusted while one of them is stale. A chain `A -> B -> C` therefore shows the
message on both `B` and `C` when `A` fails, and clears when `A` recovers.

### Inputs that handle failures

A component opts in per input with `handles_failures` in `@register`. That input
then receives the `param.ReactiveError` itself, and its tile shows no message
because the component is expected to present the failure in its own way. A
failure counts as a value for a required input that handles failures, so its
placeholder gives way and the component renders:

```python
import param
import panel as pn
from panel_flowdash import register


@register(component=True, handles_failures=["data"])
class Table(pn.viewable.Viewer):
    data = param.Parameter()

    @param.depends("data")
    def __panel__(self):
        if isinstance(self.data, param.ReactiveError):
            return pn.ui.Alert(object=f"No data: {self.data.exception}", severity="error")
        return pn.ui.DataFrame(self.data)
```

The parameter behind a handling input must accept a failure, so it must be an
untyped `param.Parameter`. Declaring a typed one, or naming an input the
component does not have, raises a `ValueError` when the component is loaded. For
a function component list the input in `requires` as well as in
`handles_failures`.

An output that depends on a handling input carries the failure on by itself:
Param does not call a bound function with a `ReactiveError` argument unless it
is told to, and returns the failure instead.

### List inputs

A list input fails as a whole. If any connected member fails, the input is
failed and keeps its last list; showing only the members that still work would
pass off a partial result as the full one. A list input that handles failures
receives a single `param.ReactiveError` in place of the list. When every member
is healthy again the list resumes.

### Validation

Connection validation and edge transforms skip failures instead of raising on
them: a failure is no value to type-check, and a transform step hands it on
untouched.

---

## Remove edges and nodes

```python
graph.remove_edge("selector_1", "company", "chart_1", "company")
```

Removing an edge unsubscribes the watcher and resets the target port to its
default value, or to the literal value set on it.

```python
graph.remove_node("selector_1")
```

Removing a node clears all connected edges automatically and detaches its
state from everything it was bound to, so it keeps its last values but no
longer receives new ones.

## Set a value on an unconnected input

An input can hold a literal value instead of a connection, e.g. a fixed filter
value or a KPI reference, so it needs no extra node. In the editor it is set in
the inspector beside the input, or with `FlowDash.set_input_value`; dashboards
store it under the node's `inputs` (see
[Nodes](../reference/dashboard-yaml.md#nodes)). On a graph:

```python
graph.set_literal("chart_1", "company", "ACME")
assert graph.get_state("chart_1").company == "ACME"
graph.clear_literal("chart_1", "company")
```

A connection always wins: the literal applies while the input is unwired and
again once its edge is removed. While connected, the inspector shows the value
greyed out as *Ignored while connected*, with a **Disconnect to use** button
that removes the input's connections so the value applies. Only values a
dashboard file can hold are literals (numbers, text, booleans, lists and
mappings, or a selector's options), checked against the input like a connected
value.

---

## Query state

```python
state = graph.get_state("chart_1")
current_value = state.company

all_edges = graph.edges
all_node_ids = graph.node_ids
```
