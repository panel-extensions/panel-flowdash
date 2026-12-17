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
from urllib.parse import urlsplit

from bokeh.models import ImportedStyleSheet
from panel.io import resources
from panel.io.state import state
from panel.viewable import Viewable
from panel.widgets import Tabulator

from panel_flowdash.ui.compiled import AssetSheet

if t.TYPE_CHECKING:
    from bokeh.model import Model
    from bokeh.models import StyleSheet

#: The CSS class of a frame whose tables are drawn flush.
FLUSH_TABLES_CLASS = "fd-flush-tables"

#: panel-material-ui's Tabulator theme class without the outline and rounded corners.
BORDERLESS_CLASS = "pmui-borderless"

#: The CSS variable a frame sets to the surface its tables sit on.
FRAME_SURFACE = "--fd-frame-surface"


def _is_frame(viewable: Viewable) -> bool:
    return FLUSH_TABLES_CLASS in (getattr(viewable, "css_classes", None) or ())


def _table_stylesheet(sheet: str | StyleSheet) -> str | StyleSheet:
    """Use Panel's npm URL inside the shadow root if the local Tabulator theme is missing."""
    if not isinstance(sheet, ImportedStyleSheet):
        return sheet
    local = urlsplit(sheet.url)
    if local.netloc:
        return sheet

    # Keep Panel's Tabulator model lazy until a table is rendered.
    from panel.models.tabulator import CSS_URLS, THEME_PATH, THEME_URL

    prefix = f"{resources.LOCAL_DIST}bundled/datatabulator/{THEME_PATH}"
    filename = local.path.partition(prefix)[2]
    if not filename or THEME_URL + filename not in CSS_URLS:
        return sheet
    if not (resources.BUNDLE_DIR / "datatabulator" / THEME_PATH / filename).is_file():
        return resources.imported_stylesheet(THEME_URL + filename)
    return sheet


def flush_table(table: Tabulator, root: Model | None = None) -> None:
    """Draw *table* without its margin and outline, also in its model under *root*."""
    sheet = AssetSheet("table-surface")
    url = sheet.url(state.curdoc)
    surface = url or sheet.text()
    update: dict[str, t.Any] = {}
    if table.margin != 0:
        update["margin"] = 0
    if BORDERLESS_CLASS not in table.theme_classes:
        update["theme_classes"] = [*table.theme_classes, BORDERLESS_CLASS]
    if surface not in table.stylesheets:
        update["stylesheets"] = [*table.stylesheets, surface]
    if update:
        table.param.update(update)
    # A root being rendered is not registered yet, so the update above skips its model.
    model = table._models.get(root.ref["id"], (None,))[0] if root is not None else None
    if model is not None:
        props = table._process_param_change({"margin": 0, "theme_classes": table.theme_classes})
        updates = {k: v for k, v in props.items() if getattr(model, k) != v}
        # Appended to the model's own list: processing ``stylesheets`` would drop
        # the ones the design injects, such as panel-material-ui's tabulator.css.
        sheets = [_table_stylesheet(sheet) for sheet in model.stylesheets]
        if not any(
            getattr(sheet, "url", getattr(sheet, "css", sheet)) == surface for sheet in sheets
        ):
            sheets.append(resources.imported_stylesheet(url) if url else surface)
        if sheets != model.stylesheets:
            updates["stylesheets"] = sheets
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
