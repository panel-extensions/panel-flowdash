# Assets

Everything people make in FlowDash is an **asset**: one stored model,
`AssetModel`, kept in the project's asset store. Assets come in three kinds,
told apart by `kind`, and they share one shape: a graph of nodes and edges,
the turns that changed it, settings, an owner and sharing rules.

| Kind | What it is for | Who sees it | Holds |
|---|---|---|---|
| `dashboard` | Views laid out as tiles, for people to read and filter | The owner, and whoever it is shared with | Nodes, edges, tile layout, filters, parameters, groups, an optional report |
| `report` | A document of headings, prose with live values and node blocks | Shared like a dashboard | Nodes, edges and the report document, no tile layout |
| `chat` | One person's questions and answers | Only its owner | Its answers as nodes, its turns, its scope |

---

## The parts of an asset

- **Nodes** (`items`) are placed components, each with its config and a name
  that is unique within the asset. Edges connect an output port of one node
  to an input port of another. See [The node graph](dataflow.md).
- **Turns** record who changed the asset and why: each request to the
  assistant, each answer added from Explore or a chat, and each burst of
  edits by hand between them. Every
  node keeps its `origin`, the turn that created it, which is how **How was
  this made?** finds its request.
- **Settings** belong to the asset as a whole: its description, refresh
  period, tile frames, and what viewers may do.
- **Parameters**, **groups**, **filters** and the **report** are optional
  parts a dashboard can have; a report asset always has a report.
- **Owner**, **permission** and **revision** stay with the stored asset. A
  dashboard file you download or import never carries them.

The [Dashboard YAML Format](../reference/dashboard-yaml.md) writes the parts
people author as a file, and [Persist Dashboards](../how-to/persist-dashboards.md#dashboard-data-model)
describes the Python model.

## How assets relate

**Create report from this dashboard**, in a dashboard's menu, copies the
dashboard's whole graph into a new report asset, seeded with the dashboard's
charts and sections (or empty), which is independent from then on and links
back to the dashboard it came from. **Create dashboard from this report** does
the reverse, laying out the report's charts as tiles. Each node of the copy
records the node it was copied from, and the two assets link to each other
from a chip next to the title and the menu's Related section.

A chat never shows its answers to anyone else. **Add to…** copies an answer,
with the nodes it is built from, onto a dashboard or report the person may
edit, reusing nodes the target already has. **Make a dashboard** does the
same for several answers at once. The chat remembers what was made from it.

Explore answers asked on a dashboard are not part of it either: they are
built beside it, reading its nodes, until someone adds them.

## Versions and revisions

Every edit to an asset becomes a version of its edit history, which the store
keeps, so undo reaches across sessions and a whole request to the assistant
undoes in one step. Separately, every save bumps the asset's `revision`: a
save made from an older revision is refused instead of overwriting someone
else's work.

See [Undo, redo and the edit history](../how-to/persist-dashboards.md#undo-redo-and-the-edit-history)
and [Concurrent edits](../how-to/persist-dashboards.md#concurrent-edits).

## Templates and imports

A new dashboard starts blank or from a template, and a dashboard file
downloaded from one project can be imported into another. Items whose
component is missing, or that the person may not use, are kept as
placeholders and saved back unchanged rather than dropped.

See [Export and import dashboard files](../how-to/persist-dashboards.md#export-and-import-dashboard-files)
and [Items that cannot be restored](../how-to/persist-dashboards.md#items-that-cannot-be-restored).
