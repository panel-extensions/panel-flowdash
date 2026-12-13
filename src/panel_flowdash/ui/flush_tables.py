"""Tables drawn flush inside the frames fd draws around views: tiles and report blocks.

panel-material-ui outlines a ``Tabulator`` like a Material UI data grid, and
Panel gives it a margin. Inside a tile or a report block, which is already a
card, that draws a card in a card, so every ``Tabulator`` inside a view marked
with :data:`FLUSH_TABLES_CLASS` loses its margin and outline, keeping its
header and row dividers.

The table may sit in the shadow roots of layouts the component draws, out of
reach of the frame's stylesheets, and a component may draw a new table
whenever its data changes. So a Panel preprocessing hook, which runs whenever
models are rendered, including a view that re-renders inside a frame, sets the
table's own ``margin`` and ``theme_classes``. This overrides any margin the
component sets on a table inside a frame, and is one-way: a table later shown
outside a frame stays flush. Frames are marked whether or not the tile or block
draws a card, so tables are flush in unframed tiles and blocks too.
"""

from __future__ import annotations

import typing as t

from panel.viewable import Viewable
from panel.widgets import Tabulator

if t.TYPE_CHECKING:
    from bokeh.model import Model

#: The CSS class of a frame whose tables are drawn flush.
FLUSH_TABLES_CLASS = "fd-flush-tables"

#: panel-material-ui's Tabulator theme class without the outline and rounded corners.
BORDERLESS_CLASS = "pmui-borderless"

#: The CSS variable a frame sets to the surface its tables sit on.
FRAME_SURFACE = "--fd-frame-surface"

# Frozen columns are opaque, painted MUI's paper; in a frame they take the
# frame's surface instead, so they don't show as a darker strip on a card.
_FROZEN_CSS = (
    f":host {{ --pmui-paper: var({FRAME_SURFACE}, var(--mui-palette-background-paper, #fff)); }}"
)


def _is_frame(viewable: Viewable) -> bool:
    return FLUSH_TABLES_CLASS in (getattr(viewable, "css_classes", None) or ())


def flush_table(table: Tabulator, root: Model | None = None) -> None:
    """Draw *table* without its margin and outline, also in its model under *root*."""
    update: dict[str, t.Any] = {}
    if table.margin != 0:
        update["margin"] = 0
    if BORDERLESS_CLASS not in table.theme_classes:
        update["theme_classes"] = [*table.theme_classes, BORDERLESS_CLASS]
    if _FROZEN_CSS not in table.stylesheets:
        update["stylesheets"] = [*table.stylesheets, _FROZEN_CSS]
    if update:
        table.param.update(update)
    # A root being rendered is not registered yet, so the update above skips its model.
    model = table._models.get(root.ref["id"], (None,))[0] if root is not None else None
    if model is not None:
        props = table._process_param_change({"margin": 0, "theme_classes": table.theme_classes})
        updates = {k: v for k, v in props.items() if getattr(model, k) != v}
        # Appended to the model's own list: processing ``stylesheets`` would drop
        # the ones the design injects, such as panel-material-ui's tabulator.css.
        if not any(getattr(sheet, "css", sheet) == _FROZEN_CSS for sheet in model.stylesheets):
            updates["stylesheets"] = [*model.stylesheets, _FROZEN_CSS]
        if updates:
            model.update(**updates)


def flush_framed_tables(
    view: Viewable, root: Model, changed: Viewable | None = None, old_models: t.Any = None
) -> None:
    """Draw the tables that *changed* renders inside a frame of *view* flush."""
    tables = (changed or view).select(Tabulator)
    if not tables:
        return
    framed = {id(table) for frame in view.select(_is_frame) for table in frame.select(Tabulator)}
    for table in tables:
        if id(table) in framed:
            flush_table(table, root)


if flush_framed_tables not in Viewable._preprocessing_hooks:
    Viewable._preprocessing_hooks.append(flush_framed_tables)
