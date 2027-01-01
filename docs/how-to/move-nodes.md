# Move or Copy Nodes to Another Dashboard or Report

A dashboard that has grown two topics can be split in two, a useful piece of
one (a KPI row, a filter with its queries) can go to another, and an
exploration on the canvas can become a dashboard or report of its own.
**Move to…** takes nodes out of the open dashboard or report and puts them in
another one; **Copy to…** puts copies there and leaves the open one as it is.

## Start a move or a copy

Both actions open the same dialog, preset to move or to copy:

- **A tile**: in view mode, choose **Move to…** or **Copy to…** in the tile's
  ⋮ menu. When the tile's node is part of a selection on the canvas, the
  whole selection goes.
- **The canvas**: select one node and choose **Move to…** or **Copy to…** in
  the inspector's ⋮ menu, or select several and use the **Move to…** and
  **Copy to…** buttons under their count.
- **A report block**: a node or group block's ⋮ menu has both actions; a
  group block sends the group's nodes.
- **The command palette**: with nodes selected, search for **Move to…** or
  **Copy to…**.
- **The agent**: ask it to split the dashboard or send part of it elsewhere.
  It never moves anything on its own. Instead its proposal waits in the
  pending dock above the chat's input, with the same preview the dialog
  gives: **Confirm** runs it, **Change** opens the dialog prefilled with its
  nodes and target so you can adjust them, and **Cancel** drops it. Text you
  type in the input meanwhile is sent to the agent as your reason.

  ![The agent's proposal to move a node, waiting in the dock above the chat's input](../assets/images/move-agent-proposal.png)

You need to be able to edit the dashboard or report you start from, and the
dialog only lists the dashboards and reports you may edit.

## Pick where the nodes go

In **To**, search for a dashboard or report by title, or pick **New
dashboard** or **New report** and give it a title. **Move** and **Copy**
switch between the two actions.

![The Move to… dialog with an existing dashboard picked](../assets/images/move-to-dialog.png)

The dialog previews what will happen before anything changes, for example
"1 node moves to *Outputs*. 1 upstream node is copied because *spare* still
uses it."

## What goes along

- **What the nodes need.** The upstream nodes a selected node reads from go
  along, so it keeps working in its new place.
- **Upstream that stays in use is copied.** An upstream node that something
  left behind still reads from stays where it is, and the target gets a copy.
  When the target already has an equivalent node (same component, settings
  and inputs), it reuses that one instead of adding a second.
- **Tiles and blocks.** Tiles keep their size and frame and are placed after
  the target's tiles, in their order. In a report, the nodes' blocks are
  added at the end.
- **Groups, parameters and filters.** A group goes along when all its nodes
  do; otherwise the moving nodes leave it. Dashboard parameters on the nodes
  and the global filters that apply to them are copied, or reused when the
  target has a filter on the same column.
- **Comments and history.** Comment threads on moved nodes move with them,
  and both dashboards' version history record the change ("Moved 4 nodes to
  *Merchant compromise*").

A moved node keeps its identity (its `uid`), so links to it and its history
stay with it. Copies get a new identity and remember what they were copied
from.

## Nodes left behind that read from moved ones

When something that stays reads from a node you move, the dialog asks what to
do with it:

- **Keep a copy here** (the default): the source keeps a copy of the moved
  node, so both dashboards keep working.
- **Move them too**: the nodes that read from the selection move as well.
- **Disconnect them**: they stay without that input and show their empty
  state.

![The dialog asking about nodes left behind](../assets/images/move-to-downstream.png)

## Undo a move

A move is one step in the history of the dashboard you moved from. **Undo**
in the dialog right after the move, or undo in the editor later in the same
session, brings the nodes back and takes them out of the target again, or
deletes a dashboard or report the move created. If someone has changed the
target since, or you may no longer edit it, it keeps its nodes and the undo
only brings them back to the source. Redo sends them to the target again,
unless the target changed after the undo, in which case they stay where they
are.

## From Python

`FlowDash.move_to` does the same as the dialog:

```python
done = editor.move_to(["revenue_chart"], kind="report", title="Revenue review")
done = editor.move_to(["kpi_row"], "b41c2d9e0f12", mode="copy")
```

The graph operation underneath works on two models and is documented in
[graph_ops](../reference/api/graph_ops.md): `plan_move` works out what a move
would do, `move_nodes` and `copy_into` carry it out.
